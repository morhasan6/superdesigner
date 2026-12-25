"""laser - rays from every point of the free floor to the nearest obstacle. Exact widths come from the drawing, not the picture."""
from plan_eye import *
from shapely.strtree import STRtree
from shapely.ops import nearest_points
OBST = {"wall","wal","newwall","wall new","עמוד","קיר פח פלדה","window","furn","כלים סניטרים","sanit","0"}
def role(p):
    l=p.layer.lower()
    if p.kind in("text",) or p.block in("DIMENSION","LEADER","MULTILEADER"): return "note"
    if l.startswith(("dim","txt","tr_","d-txt","harisa","be-harisa")): return "note"
    if re.match(r"N?DOOR|DELET|דלת",p.block or "",re.I): return "door"
    if l in("wall","wal","newwall","wall new","קיר פח פלדה"): return "wall"
    if l=="עמוד": return "column"
    if l in("window",): return "glass"
    if l in("door","door."): return "door"
    if l in("furn",): return "furniture"
    if l in("כלים סניטרים","sanit"): return "sanitary"
    if l=="hide": return "above"
    if l in("light","ceiling-lam","ceiling-net","ceiling","תקרה"): return "ceiling"
    if l=="elc": return "electric"
    if l=="binuy": return "demolition"
    if l in("floor","hatch","be-mahsan","be-shpachtel","be-hipui","be-kir-yarok","be-panel","be-ibui"): return "finish"
    return "unknown"
def is_obst(p, S):
    r=role(p)
    if p.kind in("text","hatch"): return False
    return r in("wall","column","glass","furniture","sanitary")
def scan(S, start, ignore=(), thr=90, look=200, px=1.0):
    """start: a point on the floor (inside the entrance). thr: narrowest acceptable cm."""
    w,h=int(S["size"][0]/px)+3,int(S["size"][1]/px)+3
    own=np.zeros((h,w),np.int32); O=[]; idx={}
    for p in S["P"]:
        if not is_obst(p,S) or p.handle in ignore: continue
        i=idx.setdefault((p.handle,role(p)),len(idx)+1)
        cv2.polylines(own,[np.round(np.array(p.pts)/px*16).astype(np.int32)],False,i,1,cv2.LINE_8,4)
        O.append((i,p))
    names={i:k for k,i in idx.items()}
    free=(own==0).astype(np.uint8)
    for d in S.get("openings",[]): cv2.fillPoly(own,[np.round(np.array(d)/px).astype(np.int32)],0)
    free=(own==0).astype(np.uint8)
    n,lab=cv2.connectedComponents(free,connectivity=4)
    inside=lab==lab[int(start[1]/px),int(start[0]/px)]
    solid=(~inside).astype(np.uint8)
    dt,lp=cv2.distanceTransformWithLabels((1-solid).astype(np.uint8),cv2.DIST_L2,5,labelType=cv2.DIST_LABEL_PIXEL)
    owner=np.zeros(lp.max()+1,np.int32); zz=solid>0
    # owner of the solid pixel, taken from the drawn line on its edge
    own_f=cv2.dilate(own.astype(np.float32),np.ones((3,3))).astype(np.int32); o=np.where(own>0,own,own_f); owner[lp[zz]]=o[zz]
    near=owner[lp]
    # basins of the distance field (h-maxima), then every saddle between neighbours is a passage
    from scipy import ndimage as nd
    from skimage.segmentation import watershed
    from skimage.morphology import h_maxima
    d=dt*px; q=(np.minimum(d,look)*2).astype(np.uint16)
    mk,_=nd.label(h_maxima(q,8)*inside); ws=watershed(-q.astype(np.int32),mk,mask=inside)
    P={}
    for a,b,da,db,sl in((ws[:,:-1],ws[:,1:],d[:,:-1],d[:,1:],0),(ws[:-1],ws[1:],d[:-1],d[1:],1)):
        ys,xs=np.nonzero((a!=b)&(a>0)&(b>0)); v=np.minimum(da[ys,xs],db[ys,xs])
        for y,x,vv,i,j in zip(ys,xs,v,a[ys,xs],b[ys,xs]):
            k=(min(i,j),max(i,j))
            if vv>P.get(k,(0,))[0]: P[k]=(float(vv),x*px,y*px)
    top=nd.maximum(d,ws,range(1,ws.max()+1)); area=nd.sum(inside,ws,range(1,ws.max()+1))
    return dict(d=d,near=near,inside=inside,ws=ws,saddles=P,peak=top,area=area,names=names,O=O,px=px,own=own)
def exact(R, x, y, r):
    """two nearest DIFFERENT sides around the neck, measured on the real lines"""
    if "tree" not in R: R["geo"]=[LineString(o.pts) for _,o in R["O"]]; R["tree"]=STRtree(R["geo"])
    p=Point(x,y); C_=p.buffer(r+12); L=[]
    for k in R["tree"].query(C_):
        i=R["O"][k][0]; g=R["geo"][k]
        if g.distance(p)<r+10:
            c=g.intersection(C_)
            if c.is_empty: continue
            q=nearest_points(c,p)[0]; L.append((q.distance(p),i,c,math.atan2(q.y-y,q.x-x)))
    L.sort(key=lambda t:t[0]); best=None
    if not L: return None
    for a in L[:6]:
        for b in L:
            da=abs((a[3]-b[3]+math.pi)%(2*math.pi)-math.pi)
            if da<math.radians(100): continue
            w=a[2].distance(b[2])
            if best is None or w<best[0]-1e-6:
                u,v=nearest_points(a[2],b[2]); best=(w,a[1],b[1],(u.x,u.y),(v.x,v.y))
    return best
