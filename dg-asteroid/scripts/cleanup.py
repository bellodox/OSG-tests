import numpy as np
def clean(V, F, hmin):
    """Collapse the shortest edge, or flip the longest, of thin triangles; keeps the surface closed."""
    V=[np.array(p,float) for p in V]; F={i:list(map(int,f)) for i,f in enumerate(F)}
    vf={}
    for i,f in F.items():
        for v in f: vf.setdefault(v,set()).add(i)
    nb=lambda v:{u for i in vf[v] for u in F[i]}-{v}
    def alt(f):
        a,b,c=(V[i] for i in f); L=max(np.linalg.norm(a-b),np.linalg.norm(b-c),np.linalg.norm(c-a))
        return np.linalg.norm(np.cross(b-a,c-a))/L if L else 0.0
    normal=lambda p:np.cross(p[1]-p[0],p[2]-p[0])
    for _ in range(30):
        bad=sorted((i for i in F if alt(F[i])<hmin), key=lambda i:alt(F[i]))
        if not bad: break
        changed=0
        for i in bad:
            if i not in F or alt(F[i])>=hmin: continue
            f=F[i]; E=sorted(((np.linalg.norm(V[f[k]]-V[f[(k+1)%3]]),k) for k in range(3)))
            done=False
            for length,k in E[:2]:               # collapse
                if length>2.5*hmin: break
                u,v=f[k],f[(k+1)%3]
                if len(nb(u)&nb(v))!=2: continue
                mid=(V[u]+V[v])/2; shared=vf[u]&vf[v]; ok=True
                for j in (vf[u]|vf[v])-shared:
                    old=[V[w] for w in F[j]]; new=[mid if w in (u,v) else V[w] for w in F[j]]
                    if np.dot(normal(old),normal(new))<=0: ok=False;break
                if not ok: continue
                V[u]=mid
                for j in list(shared):
                    for w in F[j]: vf[w].discard(j)
                    del F[j]
                for j in list(vf[v]):
                    F[j]=[u if w==v else w for w in F[j]]; vf[u].add(j)
                del vf[v]; done=True; break
            if not done:                          # flip the longest edge
                k=E[2][1]; u,v,w=f[k],f[(k+1)%3],f[(k+2)%3]
                other=[j for j in vf[u]&vf[v] if j!=i]
                if len(other)!=1: continue
                j=other[0]; x=(set(F[j])-{u,v}).pop()
                if x in nb(w): continue
                n1,n2=[u,x,w],[x,v,w]
                if min(alt(n1),alt(n2))<=min(alt(F[i]),alt(F[j])): continue
                for t,new in ((i,n1),(j,n2)):
                    for y in F[t]: vf[y].discard(t)
                    F[t]=new
                    for y in new: vf[y].add(t)
                done=True
            changed+=done
        if not changed: break
    used=sorted({v for f in F.values() for v in f}); m={v:n for n,v in enumerate(used)}
    return np.array([V[v] for v in used]), np.array([[m[v] for v in F[i]] for i in sorted(F)])
