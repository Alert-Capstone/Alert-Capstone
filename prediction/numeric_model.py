"""Causal five-minute sensor forecasts with a separate selection/calibration/test split."""
from __future__ import annotations
import numpy as np

STEP = 300
LAGS = 6
HORIZON = 6
TRAIN_END = 8*86400
SELECT_START, SELECT_END = TRAIN_END+1800, 10*86400
CAL_START, CAL_END = SELECT_END+1800, 12*86400
TEST_START = CAL_END+1800


def designs(values, times, center, scale):
    rows = np.full((len(values), LAGS+3), np.nan)
    if len(values)<LAGS:
        return rows
    windows = np.lib.stride_tricks.sliding_window_view(values,LAGS)
    valid = np.all(np.isfinite(windows),axis=1)
    valid &= np.all(np.diff(np.lib.stride_tricks.sliding_window_view(times,LAGS),axis=1)==STEP,axis=1)
    ids = np.flatnonzero(valid)+LAGS-1
    angle = 2*np.pi*(times[ids]%86400)/86400
    rows[ids] = np.column_stack(((windows[valid]-center)/scale,np.sin(angle),np.cos(angle),np.ones(len(ids))))
    return rows


def predictions(model, values, times):
    a = designs(values,times,float(model['center']),float(model['scale']))
    base = np.repeat(values[:,None],HORIZON,axis=1)
    ridge = base + (a @ model['coef'])*float(model['scale'])
    base[~np.all(np.isfinite(a),axis=1)] = np.nan
    return ridge,base


def infer(model, values, times, index):
    if index<LAGS-1 or index>=len(values):
        return None
    # Only the last six observations are supplied, including at the end of a recording.
    ridge,base = predictions(model,values[index-LAGS+1:index+1],times[index-LAGS+1:index+1])
    out = (ridge if str(model['selected'])=='ridge' else base)[-1]
    return out if np.all(np.isfinite(out)) else None


def cumulative(errors,times,mask):
    out = np.full(len(errors),np.nan)
    prior = None
    for i,value in enumerate(errors):
        if not mask[i] or not np.isfinite(value):
            prior=None
            continue
        if i==0 or times[i]-times[i-1]!=STEP:
            prior=None
        prior = value if prior is None else .3*value+.7*prior
        out[i]=prior
    return out


def flags_for(score,times):
    flags = np.zeros(len(score),bool)
    run=0
    for i,value in enumerate(score):
        if i and times[i]-times[i-1]!=STEP:
            run=0
        run=run+1 if np.isfinite(value) and value>1 else 0
        flags[i]=run>=3
    return flags


def train(values,times,kind):
    floor = .25 if kind=='temperature' else .005
    initial = values[(times<=TRAIN_END)&np.isfinite(values)]
    if len(initial)<300:
        raise ValueError('학습 관측 부족 (최소 300구간)')
    center = float(np.median(initial))
    scale = max(float(np.median(abs(initial-center))*1.4826),floor)
    a = designs(values,times,center,scale)
    targets = np.full((len(values),HORIZON),np.nan)
    if len(values)>HORIZON:
        targets[:-HORIZON] = np.lib.stride_tricks.sliding_window_view(values[1:],HORIZON)
    valid = np.all(np.isfinite(a),axis=1)&np.all(np.isfinite(targets),axis=1)
    # Target windows, like input windows, must not bridge a time gap.
    for h in range(1,HORIZON+1):
        contiguous = np.zeros(len(values),bool)
        contiguous[:-h] = times[h:]-times[:-h]==h*STEP
        valid &= contiguous
    fitmask = valid & (times+HORIZON*STEP<=TRAIN_END)
    select = valid & (times>=SELECT_START)&(times+HORIZON*STEP<=SELECT_END)
    cal = valid & (times>=CAL_START)&(times+HORIZON*STEP<=CAL_END)
    test = valid & (times>=TEST_START)
    for mask,min_n,label in [(fitmask,300,'학습'),(select,60,'선택'),(cal,60,'보정')]:
        if mask.sum()<min_n:
            raise ValueError(f'{label} 연속 관측 부족 (최소 {min_n}구간)')
    penalty=np.eye(a.shape[1])*10
    penalty[-1,-1]=0
    coef=np.linalg.solve(a[fitmask].T@a[fitmask]+penalty,
                         a[fitmask].T@((targets[fitmask]-values[fitmask,None])/scale))
    model={'center':np.array(center),'scale':np.array(scale),'coef':coef}
    ridge,base=predictions(model,values,times)
    rmse=lambda pred,mask:float(np.sqrt(np.mean((pred[mask,-1]-targets[mask,-1])**2))) if mask.any() else None
    selected='ridge' if rmse(ridge,select)<rmse(base,select) else 'persistence'
    model['selected']=np.array(selected)
    chosen=ridge if selected=='ridge' else base
    metrics={name:{'samples':int(mask.sum()),'ridge_rmse':rmse(ridge,mask),
                   'persistence_rmse':rmse(base,mask),'selected_rmse':rmse(chosen,mask)}
             for name,mask in [('selection',select),('calibration',cal),('evaluation',test)]}
    model['error_band']=np.maximum(np.quantile(abs(chosen[cal]-targets[cal]),.9,axis=0),floor)
    lower,upper=[],[]
    for hour in range(24):
        sample=values[(times<=TRAIN_END)&(times%86400//3600==hour)&np.isfinite(values)]
        if len(sample)<40:
            sample=initial
        lo,hi=np.quantile(sample,[.01,.99])
        lower.append(float(lo-floor));upper.append(float(hi+floor))
    model['lower'],model['upper']=np.array(lower),np.array(upper)
    errors=np.full(len(values),np.nan)
    errors[HORIZON:]=np.where(valid[:-HORIZON],abs(chosen[:-HORIZON,-1]-values[HORIZON:]),np.nan)
    calm=np.zeros(len(values),bool); calm[HORIZON:]=cal[:-HORIZON]
    testm=np.zeros(len(values),bool); testm[HORIZON:]=test[:-HORIZON]
    cal_score=cumulative(errors,times,calm)
    threshold=max(float(np.nanquantile(cal_score,.99)),floor)
    model['threshold']=np.array(threshold)
    score=cumulative(errors,times,testm)/threshold
    flags=flags_for(score,times)
    return model,score,flags,metrics,int(fitmask.sum())
