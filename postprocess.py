"""Analyze a closed recording with the same window builder used by live inference."""
import csv
import hashlib
import heapq
import json
import math
import uuid
from pathlib import Path

from cnn import GaitModel, GaitWindows, MODEL_DIR
from sensor_contract import SAMPLING_RATE, INPUT_LENGTH


def _stream(path, foot, processed):
    with path.open(newline='', encoding='utf-8') as file:
        for row in csv.DictReader(file):
            def value(name):
                result = float(row[name])
                if not math.isfinite(result):
                    raise ValueError(f'CSV berisi nilai tidak valid: {name}')
                return result
            axes = ('ax', 'ay', 'az', 'gx', 'gy', 'gz')
            prefix = 'corrected_' if processed else ''
            imu = [value(prefix+axis) for axis in axes] if all(row.get(prefix+axis, '') for axis in axes) else None
            keys = [f'filtered{i}' if processed else f'p{i}' for i in range(1, 9)]
            if not all(row.get(key, '') for key in keys):
                if processed:
                    raise ValueError('Model membutuhkan kolom kalibrasi yang belum tersedia')
                raise ValueError('CNN membutuhkan delapan kanal per kaki')
            data = dict(foot=foot, device_id=row['device_id'], boot_id=row['boot_id'],
                        seq=int(row['seq']), sample_index=int(row['sample_index']), t_us=int(row['esp_t_us']),
                        fs_hz=int(row['fs_hz']), pressure=[value(key) for key in keys], imu=imu,
                        sensor_valid_mask=int(row.get('sensor_valid_mask') or 255),
                        imu_valid=row.get('imu_valid', 'True').lower() not in ('false', '0'))
            rx = int(row['host_rx_us'])
            clock = None
            if all(row.get(key, '') for key in ('clock_offset_us', 'clock_rtt_us', 'clock_age_us')):
                clock = dict(offset_us=value('clock_offset_us'), rtt_us=value('clock_rtt_us'),
                             measured_host_us=rx-value('clock_age_us'))
            yield rx, data, clock, row['sequence_status']


def analyze_recording(folder):
    folder = Path(folder) if isinstance(folder, (str, Path)) else folder
    metadata = json.loads((folder / 'metadata.json').read_text(encoding='utf-8'))
    if metadata.get('status') != 'complete':
        raise ValueError('Sesi belum tersimpan lengkap')
    if metadata.get('input_format') == 'public_pressure_100hz':
        from public_model import analyze
        return analyze(folder)
    model_meta = json.loads((MODEL_DIR / 'pressure15.json').read_text(encoding='utf-8'))
    preprocessing = model_meta['preprocessing']
    processed = False
    output = folder / 'analyses' / uuid.uuid4().hex[:12]
    output.mkdir(parents=True, exist_ok=False)
    from pressure_fsm import PressureFsm
    feet = [PressureFsm(False), PressureFsm(True)]
    def update_feet(t, values):
        for i,foot in enumerate(feet):
            foot.update(t,values[i*8:i*8+8])
    builder = GaitWindows()
    builder.on_frame = update_feet
    model = None
    timeline, rows, rejects = [], 0, 0
    try:
        with (output / 'predictions.csv').open('x', newline='', encoding='utf-8') as file:
            writer = csv.DictWriter(file, fieldnames=['start_s', 'end_s', 'label', 'abnormal_probability', 'inference_ms'])
            writer.writeheader()
            if (folder / 'synchronized_frames.csv').is_file():
                from collections import deque
                window = deque(maxlen=INPUT_LENGTH)
                masks = None
                packets = folder/'received_packets.csv'
                if packets.exists():
                    with packets.open(newline='',encoding='utf-8-sig') as f:
                        masks={(r['side'],r['sequence'],r['device_timestamp_us']):int(r['sensor_valid_mask']) for r in csv.DictReader(f)}
                previous = None
                start_ns = None
                metadata.setdefault('subject',metadata.get('subjectId',''))
                with (folder/'synchronized_frames.csv').open(newline='',encoding='utf-8-sig') as source:
                    for index,row in enumerate(csv.DictReader(source)):
                        timestamp = int(row['host_synchronized_timestamp_ns'])
                        if start_ns is None:
                            start_ns = timestamp
                            metadata['started_host_us'] = start_ns/1000
                        metadata['ended_host_us'] = timestamp/1000
                        rows += 1
                        if previous is not None and timestamp-previous != 20_000_000:
                            window.clear()
                        previous = timestamp
                        covered = masks is None or all(
                            masks.get((side.upper(),row[f'{side}_sequence'],row[f'{side}_device_timestamp_us']),0)&required==required
                            for side,required in [('left',255),('right',223)])
                        if not covered or row['left_valid']!='true' or row['right_valid']!='true':
                            window.clear()
                            rejects += 1
                            continue
                        values = [float(row[f'{side}_fsr{i}']) for side in ('left','right') for i in range(1,9)]
                        update_feet(timestamp/1000,values)
                        window.append(values)
                        if len(window)==INPUT_LENGTH and (index+1-INPUT_LENGTH)%25==0:
                            if model is None:
                                model=GaitModel()
                            probability,latency=model.predict(window)
                            end=(timestamp-start_ns)/1e9
                            prediction=dict(start_s=end-(INPUT_LENGTH-1)/SAMPLING_RATE,end_s=end,
                                label='ABNORMAL' if probability>=model_meta['decisionThreshold'] else 'NORMAL',
                                abnormal_probability=probability,inference_ms=latency)
                            writer.writerow(prediction)
                            timeline.append(prediction)
                streams=[]
            else:
                streams = [_stream(folder / f'{foot}.csv', foot, processed) for foot in ('left', 'right')]
            for rx, packet, clock, status in heapq.merge(*streams, key=lambda item: item[0]):
                rows += 1
                revision = builder.revision
                ready = builder.add(packet, rx, clock, status)
                rejects += int(builder.revision != revision)
                for end, samples in ready:
                    if model is None:
                        model = GaitModel()
                    probability, latency = model.predict(samples)
                    relative_end = (end-metadata['started_host_us']) / 1e6
                    prediction = dict(start_s=relative_end-(INPUT_LENGTH-1)/SAMPLING_RATE, end_s=relative_end,
                                      label='ABNORMAL' if probability >= model_meta['decisionThreshold'] else 'NORMAL',
                                      abnormal_probability=probability, inference_ms=latency)
                    writer.writerow(prediction)
                    timeline.append(prediction)
        average = sum(p['abnormal_probability'] for p in timeline)/len(timeline) if timeline else None
        result = dict(status='complete' if timeline else 'insufficient_data', session=folder.name,
                      subject=metadata['subject'], label=metadata['label'],
                      result=('ABNORMAL' if average >= model_meta['decisionThreshold'] else 'NORMAL') if timeline else None,
                      abnormal_probability=average,
                      confidence=(average if average >= model_meta['decisionThreshold'] else 1-average) if timeline else None,
                      windows=len(timeline), rows=rows, discontinuities=rejects,
                      recording_seconds=(metadata['ended_host_us']-metadata['started_host_us'])/1e6,
                      message='Analisis selesai' if timeline else builder.message,
                      model_version=model_meta['modelVersion'], purpose=model_meta['purpose'],
                      preprocessing=preprocessing, calibration_applied_to_model=processed,
                      weights_sha256=hashlib.sha256((MODEL_DIR / 'pressure15.json').read_bytes()).hexdigest(),
                      timeline=timeline, findings=[foot.summary() for foot in feet], analysis_id=output.name)
        temporary = output / 'result.tmp'
        temporary.write_text(json.dumps(result, indent=2, allow_nan=False), encoding='utf-8')
        temporary.replace(output / 'result.json')
        return result
    except Exception:
        (output / 'INCOMPLETE.txt').write_text('Analisis gagal. Data akuisisi asli tetap tersimpan.', encoding='utf-8')
        raise
