from collections import deque
import csv

SIDES = ('left', 'right')
AXES = ('ax','ay','az','gx','gy','gz')
FRAME_COLUMNS = (
    ['host_synchronized_timestamp_ns','left_sequence','right_sequence','left_device_timestamp_us','right_device_timestamp_us']
    + [f'{side}_fsr{i}' for side in SIDES for i in range(1,9)]
    + [f'{side}_imu_{axis}' for side in SIDES for axis in AXES]
    + 'left_contact_state right_contact_state left_gait_event right_gait_event sync_error_ms left_valid right_valid left_interpolated right_interpolated gait_cycle_id activity_state used_for_ml prediction confidence ground_truth_label subject_id session_id activity_label'.split()
)

class FrameRecorder:
    def __init__(self, file, subject, session, label):
        self.writer = csv.DictWriter(file, fieldnames=FRAME_COLUMNS)
        self.writer.writeheader()
        self.tags = dict(subject_id=subject, session_id=session, activity_label=label,
                         ground_truth_label=label if label in ('NORMAL','ABNORMAL') else '')
        self.buffers = {s: deque(maxlen=400) for s in SIDES}
        self.boots = {}
        self.tick = None
        self.count = 0

    def append(self, packet, rx, clock, status):
        if status in ('duplicate','out_of_order'):
            return
        side = packet['foot']
        buf = self.buffers[side]
        if self.boots.get(side) != packet['boot_id']:
            buf.clear()
        self.boots[side] = packet['boot_id']
        if not clock or not 0 <= rx-clock['measured_host_us'] <= 30_000_000 or not 0 <= clock['rtt_us'] <= 20_000:
            buf.clear()
            return
        t = round(packet['t_us'] + clock['offset_us'])
        if abs(rx-t) > 100_000:
            buf.clear()
            return
        if buf and t <= buf[-1][0]:
            buf.clear()
        buf.append((t, packet))
        if any(not b for b in self.buffers.values()):
            return
        first = max(b[0][0] for b in self.buffers.values())
        last = min(b[-1][0] for b in self.buffers.values())
        self.tick = max(self.tick or 0, ((first+19999)//20000)*20000)
        while self.tick <= last:
            row = dict(self.tags, host_synchronized_timestamp_ns=self.tick*1000)
            errors = []
            for foot,b in self.buffers.items():
                while len(b)>1 and b[1][0]<=self.tick:
                    b.popleft()
                a,x = b[0]
                z,y = b[1] if len(b)>1 else b[0]
                interp = a < self.tick < z and z-a<=45000
                if not interp and abs(z-self.tick)<abs(a-self.tick):
                    a,x=z,y
                valid = (interp or abs(a-self.tick)<=16000) and len(x['pressure'])==8 and x.get('sensor_valid_mask',255)==255
                if interp:
                    valid = valid and len(y['pressure'])==8 and y.get('sensor_valid_mask',255)==255
                row[foot+'_valid']=str(valid).lower()
                row[foot+'_interpolated']=str(bool(interp and valid)).lower()
                if not valid:
                    continue
                w=(self.tick-a)/(z-a) if interp else 0
                row[foot+'_sequence']=x['seq']
                row[foot+'_device_timestamp_us']=x['t_us']
                errors.append(abs(self.tick-a)/1000)
                for i,v in enumerate(x['pressure'],1):
                    row[f'{foot}_fsr{i}']=v+w*(y['pressure'][i-1]-v) if interp else v
                if x.get('imu_valid',True) and x.get('imu') and (not interp or (y.get('imu_valid',True) and y.get('imu'))):
                    for i,axis in enumerate(AXES):
                        row[f'{foot}_imu_{axis}']=x['imu'][i]+w*(y['imu'][i]-x['imu'][i]) if interp else x['imu'][i]
            if len(errors)==2:
                row['sync_error_ms']=max(errors)
            self.writer.writerow(row)
            self.count+=1
            self.tick+=20000
