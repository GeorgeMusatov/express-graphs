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
    trusted=max(2,n-2) if repeat_last else n
    size=min(trusted,max(3,int(window)|1));out=[]
    for i in range(trusted):
        start=max(0,min(i-size//2,trusted-size));xx=x[start:start+size]-x[i];yy=y[start:start+size]
        good=np.isfinite(xx)&np.isfinite(yy);xx=xx[good];yy=yy[good]
        scale=np.max(np.abs(xx)) if len(xx) else 0
        if not scale or len(np.unique(xx))<2:out.append(float('nan'));continue
        degree=min(2,len(np.unique(xx))-1)
        design=np.vander(xx/scale,N=degree+1,increasing=True)
        coefficients=np.linalg.lstsq(design,yy,rcond=None)[0]
        out.append(float(-coefficients[1]/scale))
    if repeat_last:out.extend([out[-1]]*(n-len(out)))
    return out
