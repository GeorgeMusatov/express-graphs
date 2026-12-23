import numpy as np

def differential_resistance(x,y,window=7,repeat_last=True):
    """-dE/dI from local quadratic fits on actual (possibly nonuniform) I."""
    x=np.asarray(x,dtype=float);y=np.asarray(y,dtype=float);n=len(x)
    if n<2:return [float('nan')]*n
    if repeat_last and n>=4:
        trusted=differential_resistance(x[:-2],y[:-2],window,repeat_last=False)
        return trusted+[trusted[-1]]*2
    if window<3 or n<3:
        result=[]
        for i in range(n):
            j=1 if i==0 else i-1 if i==n-1 else i+1
            result.append(-(y[j]-y[i])/(x[j]-x[i]) if x[j]!=x[i] else float('nan'))
        if repeat_last and n>=3:result[-2:]=[result[-3]]*2
        elif repeat_last:result[-1]=result[-2]
        return result
    # Endpoint artifacts must not leak into the final trusted slope via the fit window.
    if repeat_last and n==3:
        return [_local_slope(x[:2]-x[0],y[:2])]*3
    size=min(n,max(3,int(window)|1))
    out=np.full(n,np.nan)
    # Solve local quadratics in small batches. Keep the lower-degree fallback
    # for repeated currents, missing values and degenerate windows.
    for start in range(0,n,2048):
        centers=np.arange(start,min(start+2048,n))
        idx=np.clip(centers-size//2,0,n-size)[:,None]+np.arange(size)
        xx=x[idx]-x[centers,None]
        yy=y[idx]
        valid=np.isfinite(xx).all(axis=1)&np.isfinite(yy).all(axis=1)
        valid&=(np.diff(np.sort(xx,axis=1),axis=1)!=0).sum(axis=1)>=2
        if valid.any():
            good=xx[valid]
            scale=np.max(np.abs(good),axis=1)
            t=good/scale[:,None]
            design=np.stack((np.ones_like(t),t,t*t),axis=-1)
            weights=np.linalg.pinv(design,rcond=np.finfo(float).eps*size)[:,1,:]
            out[centers[valid]]=-np.einsum('ij,ij->i',weights,yy[valid])/scale
        for i in np.flatnonzero(~valid):
            out[centers[i]]=_local_slope(xx[i],yy[i])
    return out.tolist()

def _local_slope(xx,yy):
    good=np.isfinite(xx)&np.isfinite(yy);xx=xx[good];yy=yy[good]
    scale=np.max(np.abs(xx)) if len(xx) else 0
    if not scale or len(np.unique(xx))<2:return float('nan')
    degree=min(2,len(np.unique(xx))-1)
    design=np.vander(xx/scale,N=degree+1,increasing=True)
    coefficients=np.linalg.lstsq(design,yy,rcond=None)[0]
    return float(-coefficients[1]/scale)
