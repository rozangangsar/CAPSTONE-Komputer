from collections import deque
import numpy as np

class PressureFsm:
    def __init__(self,right):
        self.right=right
        self.history=deque(maxlen=200)
        self.last=None
        self.cycles=0
        self.strikes=0
        self.reset()

    def reset(self):
        self.history.clear()
        self.active=np.zeros(8,dtype=bool)
        self.state=self.candidate=None
        self.stable=0
        self.last_strike=None

    def update(self,t,values):
        if self.last is not None and not 0<t-self.last<=60000:
            self.reset()
        self.last=t
        self.history.append(values)
        if len(self.history)<50:
            return
        low,high=np.percentile(self.history,[5,95],axis=0)
        span=high-low
        threshold=low+np.where(self.active,np.maximum(10,.13*span),np.maximum(20,.2*span))
        self.active=(np.asarray(values)>threshold)&(span>=40)
        front=self.active[[2,4] if self.right else [2,4,5]]
        heel=self.active[0]
        state=('FOF' if heel else 'HER') if front.all() else ('HES' if heel else 'OTHER' if front.any() else 'AIR')
        self.stable=self.stable+1 if state==self.candidate else 1
        self.candidate=state
        if self.stable>=2 and self.state!=state:
            if self.state=='AIR' and state=='HES':
                self.strikes+=1
                if self.last_strike is not None and 400000<t-self.last_strike<4000000:
                    self.cycles+=1
                self.last_strike=t
            self.state=state

    def summary(self):
        side='Kanan' if self.right else 'Kiri'
        return f'{side}: {self.cycles} kandidat siklus, {self.strikes} kontak tumit.'
