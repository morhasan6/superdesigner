from laser import *
import laser
role=lambda p: laser.role(p)
AISLE=60; GROUP=None; CHAIRS=None; TABLES=None
FAC=[]
LOST=[]
SKIPDIM=lambda l: False
def solid_(q):
    """outline without holes; never lets a piece vanish silently"""
    from shapely import make_valid,set_precision
    p=Polygon(q.exterior); a=abs(p.area)
    for f in(lambda:p.buffer(0).buffer(-.15).buffer(0),lambda:make_valid(p).buffer(-.15),lambda:set_precision(p,.01).buffer(-.15),lambda:set_precision(make_valid(p),.05).buffer(-.1),lambda:unary_union([q,*[Polygon(r) for r in q.interiors]]).buffer(-.15)):
        try: z=f()
        except Exception: continue
        if z.area>.8*a-.2*p.length: return z
    LOST.append(a); return q.convex_hull
def footprints(S):
    G=C.defaultdict(list)
    for p in S["P"]:
        if role(p) in("furniture","sanitary") and p.kind not in("text","hatch"): G[p.handle].append(LineString(p.pts))
    # furniture drawn as loose lines: lines that touch are one piece, named by its first handle
    loose=[h for h in G if S["tops"].get(h) is not None and (S["tops"][h].dxftype() in("LINE","ARC","SPLINE") or S["tops"][h].dxftype()=="LWPOLYLINE" and not S["tops"][h].closed)]
    if loose:
        U=[unary_union(G[h]) for h in loose]; tr=STRtree(U); par=list(range(len(loose)))
        def f(i):
            while par[i]!=i: par[i]=par[par[i]]; i=par[i]
            return i
        for i,u in enumerate(U):
            for j in tr.query(u.buffer(.6),predicate="intersects"): par[f(i)]=f(j)
        gr=C.defaultdict(list)
        for i,h in enumerate(loose): gr[f(i)].append(h)
        S["groups"]={}
        for hs in gr.values():
            for h in hs[1:]: G[hs[0]]+=G.pop(h)
            S["groups"][hs[0]]=hs
    F={}
    for h,ls in G.items():
        u=unary_union([g.buffer(.15) for g in ls]); parts=getattr(u,"geoms",[u])
        F[h]=[z for q in parts if q.geom_type=='Polygon' and abs(Polygon(q.exterior).area)>20 for z in [solid_(q)] if not z.is_empty]
    return F
def label(S,h):
    e=S["tops"][h]; return e.dxf.name if e.dxftype()=="INSERT" else {"LWPOLYLINE":"מלבן","CIRCLE":"עיגול","LINE":"קו"}.get(e.dxftype(),e.dxftype())
CHAIR=re.compile("chair|SET|DINING|42352243",re.I)
def run(S,start=(1850,700),thr=90,facade=FAC):
    I=[]; add=lambda kind,state,at,why,ids,val=None: I.append(dict(kind=kind,state=state,at=[round(at[0],1),round(at[1],1)],why=why,ids=sorted(set(ids)),val=val))
    # ledger: every top element is either understood or listed
    led=C.Counter(); unk=C.Counter(); bytop={}
    for p in S["P"]: bytop.setdefault(p.handle,p)
    for h,p in bytop.items():
        r=role(p); led[r]+=1
        if r=="unknown": unk[p.layer]+=1
    # collisions
    F=footprints(S); FL=[(h,g) for h,v in F.items() for g in v]; T=STRtree([g for _,g in FL])
    seen=set(); joined=C.Counter(); nested=0; sets=[]
    sig={}
    for h,v in F.items():
        if not v: continue
        u=unary_union(v)
        if u.is_empty: continue
        k=(S["tops"][h].dxftype(),label(S,h),round(u.area),*(round(z) for z in u.bounds))
        if k in sig: seen|={(h,sig[k]),(sig[k],h)}; c=u.representative_point(); add("overlap","fail",(c.x,c.y),f"אותו פריט פעמיים: {label(S,h)}",[h,sig[k]],round(u.area))
        else: sig[k]=h
    for i,(h,g) in enumerate(FL):
        for j in T.query(g,predicate="intersects"):
            h2,g2=FL[j]
            if j<=i or h2==h or (h,h2) in seen: continue
            x=g.intersection(g2); y=x.buffer(-1)
            if y.is_empty: continue
            inside=min(g.area,g2.area)*.9<x.area
            same=abs(g.area-g2.area)<.02*g.area and x.area>.98*g.area
            seen|={(h,h2),(h2,h)}
            c=y.representative_point()
            if not same:
                b1=x.minimum_rotated_rectangle; q=list(b1.exterior.coords); thick=min(math.dist(q[0],q[1]),math.dist(q[1],q[2])) if hasattr(b1,"exterior") else 0
                if CHAIRS and bool(CHAIRS.search(label(S,h)))!=bool(CHAIRS.search(label(S,h2))):
                    o_=label(S,h2) if CHAIRS.search(label(S,h)) else label(S,h)
                    if TABLES.search(o_): nested+=1; continue
                n1,n2=(S["tops"][z].dxftype()=="INSERT" for z in(h,h2))
                if n1!=n2 and GROUP and GROUP.search(label(S,h if n1 else h2)) and (g2 if n1 else g).area>20000: nested+=1; add("set","side",(c.x,c.y),"מושב על משטח גדול",[h,h2],round(x.area)); I[-1]["reason"]="כנראה שטיח"; continue
                if x.buffer(-2.6).is_empty and n1 and n2: joined[tuple(sorted((label(S,h),label(S,h2))))]+=1; continue     # units that share a post
                if inside and not(n1 and n2): nested+=1; continue                                             # a line drawn inside a piece is its detail
                if not n1 and not n2:                                                                          # loose rectangles: bench under a table, drawn as one set
                    f=x.area/min(g.area,g2.area)
                    if f<.45 or max(g.area,g2.area)>20*min(g.area,g2.area): sets.append((h,h2,round(f,2))); add("set","side",(c.x,c.y),"שני מלבנים חופפים",[h,h2],round(x.area)); I[-1]["reason"]="כנראה ספסל מתחת לשולחן"; continue
            add("overlap","fail" if same or not inside else "review",(c.x,c.y),("אותו פריט פעמיים" if same else "פריט על פריט" if inside else "ריהוט חופף")+f": {label(S,h)} / {label(S,h2)}",[h,h2],round(x.area))
    for p in S["P"]:
        r=role(p)
        if r not in("wall","column","glass") or p.kind in("text","hatch"): continue
        L=LineString(p.pts)
        for j in T.query(L,predicate="intersects"):
            h,g=FL[j]; x=g.buffer(-2).intersection(L)
            if x.length>2 and L.length>30 and (h,p.handle) not in seen:
                seen.add((h,p.handle)); c=x.representative_point(); add("wall","fail",(c.x,c.y),f"ריהוט חוצה {'עמוד' if r=='column' else 'קיר'}: {label(S,h)}",[h,p.handle],round(x.length))
    # doors
    D=[]
    for p in S["P"]:
        if role(p)=="door" and p.kind=="arc" and 50<=p.h<=160:
            (cx,cy),a,b=p.rot; 
            if 60<=(b-a)%360<=120: D.append((p.handle,p.h,(cx,cy),Polygon([(cx,cy),*p.pts]).buffer(0)))
    for h,r,c0,sw in D:
        for j in T.query(sw,predicate="intersects"):
            x=FL[j][1].intersection(sw).buffer(-1)
            if not x.is_empty and (h,FL[j][0]) not in seen:
                seen.add((h,FL[j][0])); c=x.representative_point(); add("door","fail",(c.x,c.y),f"פתיחת דלת חסומה: {label(S,FL[j][0])}",[h,FL[j][0]],round(x.area))
    # laser: an opening with a door in it is open floor, even when a threshold line is drawn on the wall layer
    S["openings"]=[]
    WL=[LineString(p.pts) for p in S["P"] if role(p) in("wall","glass","column") and p.kind!="hatch"]; WT=STRtree(WL) if WL else None; S["doorw"]=[]
    for h,r,(cx,cy),sw in D:
        ex=list(sw.exterior.coords); best=None
        for e_ in(ex[1],ex[-2]):                       # the closed leaf lies on one of the two radii: the one that ends in jambs
            a=math.atan2(e_[1]-cy,e_[0]-cx); ux,uy=math.cos(a),math.sin(a); nx,ny=-uy,ux; mx,my=cx+ux*r/2,cy+uy*r/2; J={1:[],-1:[]}
            for t in(-14,-9,-5,-2,2,5,9,14):
                for sg in(1,-1):
                    ray=LineString([(mx+nx*t,my+ny*t),(mx+nx*t+ux*sg*(r/2+25),my+ny*t+uy*sg*(r/2+25))])
                    hit=[z for k in WT.query(ray,predicate="intersects") for z in [WL[k].intersection(ray)] if not z.is_empty and z.length<3]
                    if hit: J[sg].append(min(Point(ray.coords[0]).distance(z) for z in hit))
            band=LineString([(cx+ux*8,cy+uy*8),(cx+ux*(r-8),cy+uy*(r-8))]).buffer(5,cap_style="flat"); beside=0
            for sg in(1,-1):
                q0=Point(mx+ux*sg*(r/2+20),my+uy*sg*(r/2+20)); beside+=any(WL[k].distance(q0)<16 for k in WT.query(q0.buffer(16)))
            thr_=sum(WL[k].intersection(band).length for k in WT.query(band,predicate="intersects") if WL[k].intersection(band).length>.6*r)
            ok_=[z for z in(1,-1) if J[z] and min(J[z])>.3*r]
            full=len(ok_)==2; w1=min(J[1]) if full else r/2; w2=min(J[-1]) if full else r/2
            sc=(-beside*2-1.5*min(1,thr_/r)-(1 if full else 0),abs(w1+w2-r))
            if best is None or sc<best[0]: best=(sc,ux,uy,nx,ny,mx,my,w1,w2,full)
        c0=sw.centroid
        if best is None: S["doorw"].append(((cx,cy),r,None,h)); continue
        _,ux,uy,nx,ny,mx,my,w1,w2,full=best; S["doorw"].append(((mx,my),r,round(w1+w2,1) if full else None,h)); t=32
        S["openings"].append([(mx-ux*(w2-1)-nx*t,my-uy*(w2-1)-ny*t),(mx+ux*(w1-1)-nx*t,my+uy*(w1-1)-ny*t),(mx+ux*(w1-1)+nx*t,my+uy*(w1-1)+ny*t),(mx-ux*(w2-1)+nx*t,my-uy*(w2-1)+ny*t)])
    n0=len(S["P"]); fac=[Prim(kind="line",layer="wall",pts=f,handle="FACADE",block=None) for f in facade]; S["P"]+=fac
    S["tops"]["FACADE"]=None
    R=scan(S,start); del S["P"][n0:]
    own=lambda i: R["names"].get(i,("?",""))[0]
    # every place where two different objects face each other closer than thr, with standing room on both sides of the gap
    near,dd=R["near"],R["d"]; cand=[]; low=R["inside"]&(2*dd<thr+4)&(2*dd>18); E_=np.zeros(low.shape,bool)
    for ax in(0,1):
        q=[slice(None)]*2; r=[slice(None)]*2; q[ax]=slice(1,None); r[ax]=slice(None,-1); q,r=tuple(q),tuple(r)
        E_[r]|=(near[q]!=near[r])&low[q]&low[r]
    ys,xs=np.nonzero(E_); G=C.defaultdict(list)
    for y,x in zip(ys,xs):
        o=set(near[max(0,y-1):y+2,max(0,x-1):x+2].ravel())-{0}
        if len(o)>=2: G[tuple(sorted(o)[:2])].append((float(dd[y,x]),int(x),int(y)))
    for k,v in G.items():
        v.sort(); got=[]
        for z in v:
            if all(math.dist(z[1:],g[1:])>60 for g in got):
                got.append(z)
        cand+=got
    cand+=[(v,int(x),int(y)) for (v,x,y) in R["saddles"].values() if 18<2*v<thr+4]
    def room(x,y,e):                      # biggest standing circle on each side of the gap, reached without crossing it
        (x1,y1),(x2,y2)=e[3],e[4]; L=math.dist(e[3],e[4]) or 1; nx,ny=-(y2-y1)/L,(x2-x1)/L; w=170
        X0,Y0=max(0,x-w),max(0,y-w); I_=R["inside"][Y0:y+w,X0:x+w]; D_=dd[Y0:y+w,X0:x+w]; yy,xx=np.mgrid[Y0:Y0+I_.shape[0],X0:X0+I_.shape[1]]
        sd=(xx-(x1+x2)/2)*nx+(yy-(y1+y2)/2)*ny; out=[]
        for sg in(1,-1):
            mk=(I_&(sg*sd>1)).astype(np.uint8); n_,lb=cv2.connectedComponents(mk,connectivity=4)
            px_,py_=int(x+sg*nx*4)-X0,int(y+sg*ny*4)-Y0
            l=lb[min(max(py_,0),lb.shape[0]-1),min(max(px_,0),lb.shape[1]-1)]; out.append(float(D_[lb==l].max()) if l else 0)
        return min(out)
    def grouped(i,j):                     # sofa, armchairs and the low table between them are one seating group
        if not GROUP or i not in F or j not in F: return False
        a_,b_=(bool(GROUP.search(label(S,k))) for k in(i,j)); sm=lambda k: sum(g.area for g in F[k])<9000
        return a_ and b_ or a_ and sm(j) or b_ and sm(i)
    acc=[]
    for v,x,y in sorted(cand):
        e=exact(R,x,y,v)
        if e is None: continue
        w=e[0]; m_=((e[3][0]+e[4][0])/2,(e[3][1]+e[4][1])/2)
        if w>=thr or w<20: continue
        i,j=own(e[1]),own(e[2])
        if 'FACADE' in (i,j): continue
        if any(set(q[1])=={i,j} and math.dist(q[0],m_)<60 for q in acc): continue
        rm=2*room(int(m_[0]),int(m_[1]),e)
        if rm<max(60,w+8): continue
        acc.append((m_,(i,j)))
        side="בתוך אותו פריט" if i==j else "בתוך מערכת ישיבה אחת" if grouped(i,j) else "פינה קטנה שאין בה מקום לעמוד" if rm<AISLE else None
        add("passage","side" if side else "fail",m_,(f"בתוך מערכת {label(S,i)}" if i==j and i!="FACADE" else "מעבר צר"),[i,j],round(w,1)); I[-1]["ends"]=[e[3],e[4]]; I[-1]["reason"]=side
    # widest walk from the entrance to every part of the floor
    par={}; find=lambda z: z if par.setdefault(z,z)==z else find(par[z])
    s0=R["ws"][int(start[1]),int(start[0])]; reach={s0:9e9}; adj=C.defaultdict(list)
    for (a,b),(v,x,y) in R["saddles"].items(): adj[a].append((b,2*v,x,y)); adj[b].append((a,2*v,x,y))
    import heapq; Q=[(-9e9,s0,None)]; done={}
    while Q:
        w,z,at=heapq.heappop(Q)
        if z in done: continue
        done[z]=(-w,at)
        for o,v,x,y in adj[z]:
            if o not in done: heapq.heappush(Q,(-min(-w,v),o,at if v>-w else (x,y)))
    R["walk"]=done
    # a gap is urgent only when it is the way to a place where a person can stand; the rest go to the second list
    need=[(float(at[0]),float(at[1])) for k_,(w_,at) in done.items() if at is not None and 20<=w_<thr and 2*R["peak"][k_-1]>=80]
    for q_ in I:
        if q_["kind"]=="passage" and q_["state"]=="fail" and not any(math.dist(q_["at"],z_)<25 for z_ in need): q_["state"]="side"; q_["reason"]="יש דרך רחבה יותר לאותו מקום"
    good=np.array([0]+[1 if done.get(k,(0,))[0]>=25 else 0 for k in range(1,len(R["peak"])+1)],bool)[R["ws"]]; R["floor"]=good&R["inside"]
    n,lab,st,cen=cv2.connectedComponentsWithStats(((R["own"]==0)&~R["floor"]).astype(np.uint8),connectivity=4); R["left"]=[]
    out=lab[-2,2]
    solid=unary_union([g for _,g in FL]).buffer(3)
    for k in range(1,n):
        if st[k,4]<8000 or k==out: continue
        yy,xx=np.nonzero(lab==k); m=len(yy)//2; c=(float(xx[m]),float(yy[m]))
        if solid.contains(Point(c)): continue
        R["left"].append((st[k,4]/1e4,round(c[0]),round(c[1])))
    # dimensions
    from ezdxf.math import Vec3
    geo=[(p.handle,LineString(p.pts)) for p in S["P"] if p.kind not in("text",) and role(p)!="note"]; TG=STRtree([g for _,g in geo]); nd=0; seenD={}; role_of=[role(p) for p in S["P"] if p.kind not in("text",) and role(p)!="note"]
    for h,e in S["tops"].items():
        if e is None or e.dxftype()!="DIMENSION": continue
        ty=e.dimtype
        if ty not in(0,1): continue
        a,b=S["loc"](e.dxf.defpoint2),S["loc"](e.dxf.defpoint3)
        if not S["W"].contains(Point(a)) or not S["W"].contains(Point(b)): continue
        nd+=1; real=math.dist(a,b) if ty==1 else abs((b[0]-a[0])*math.cos(math.radians(e.dxf.angle))+(b[1]-a[1])*math.sin(math.radians(e.dxf.angle)))
        txt=e.dxf.get("text","") or ""; mid=((a[0]+b[0])/2,(a[1]+b[1])/2)
        mm=re.search(r"\d+(\.\d+)?",re.sub(r"\\[A-Za-z][^;]*;","",txt)) if txt and "<>" not in txt else None
        if mm and abs(float(mm[0])-real)>1.01 and abs(float(mm[0])*100-real)>1.01: add("dimtext","fail",mid,f"כתוב {mm[0]}, נמדד {real:.1f}",[h],round(real,1))
        for q in(a,b):
            t=TG.nearest(Point(q)); dd=geo[t][1].distance(Point(q))
            if dd>1 and not SKIPDIM(e.dxf.layer):
                # the number is still right when an edge or a corner sits on the same extension line
                an=math.atan2(b[1]-a[1],b[0]-a[0]) if ty==1 else math.radians(e.dxf.angle); ux,uy=math.cos(an),math.sin(an)
                band=Polygon([(q[0]+i*.6*ux-j*250*uy,q[1]+i*.6*uy+j*250*ux) for i,j in((-1,-1),(1,-1),(1,1),(-1,1))])
                held=any(band.contains(Point(z)) for t2 in TG.query(band,predicate="intersects") if role_of[t2] in("wall","column","glass","door","furniture","sanitary") for z in geo[t2][1].coords)
                add("dimloose","review",q,f"קצה מידה לא יושב על קו, מרחק {dd:.1f} ס\"מ ({e.dxf.layer})",[h],round(dd,1))
        k=(e.dxf.layer,tuple(round(v) for v in (*min(a,b),*max(a,b),*S["loc"](e.dxf.defpoint))))
        if k in seenD: add("dimdup","review",mid,f"מידה כפולה ({e.dxf.layer})",[h,seenD[k]])
        seenD[k]=h
    # texts
    for p in S["P"]:
        if p.kind=="text" and re.search(r"[?\ufffd]{2,}|[\x80-\x9f]",p.text or ""): add("text","review",p.pts[0],f"טקסט לא קריא: {p.text[:30]}",[p.handle])
    return dict(issues=I,ledger=led,unknown=unk,n_dims=nd,doors=len(D),joined=joined,nested=nested,R=R,tops=len(bytop))
