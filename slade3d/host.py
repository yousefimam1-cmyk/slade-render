# host.py <vo.wav> <vo.json> <dur> <out.mov> [start] : 3D Slade lip-synced from the pre-rendered loops in slade3d/loops (no Blender needed)
# vo.json = [[start,end,text],...] from Whisper. Output: 568x568 qtrle with alpha. On 1920x1080 overlay it at 1408:570 (lower right).
import sys,json,subprocess,os,re,functools,numpy as np,cv2
S=os.path.dirname(os.path.abspath(__file__));sys.path.insert(0,S);import animate as A
vo,js,D,out=sys.argv[1:5];D=float(D);t0=float(sys.argv[5]) if len(sys.argv)>5 else .25
L=S+'/loops';SQ=520;PAD=24;n=round(D*30)
subprocess.run(['ffmpeg','-v','error','-y','-i',vo,'-ar','24000','-ac','1','/tmp/h.wav'],check=True)
sr,y=A.load_wav('/tmp/h.wav');m=len(y)*30//sr;rms,cen=A.audio_features(sr,y,m);rms=A.smooth3(rms[:,None])[:,0]
rms=np.pad(rms,(0,max(0,n-m)))[:n];cen=A.lowpass(np.pad(cen,(0,max(0,n-m)))[:n],.5)
o=np.clip((rms-.12)/.6,0,1);mouth=[]
for f in range(n):
    w='A' if o[f]<.06 else 'B' if o[f]<.3 or cen[f]>2900 else 'D' if cen[f]<950 else 'C'
    if len(mouth)>1 and w!=mouth[-1] and mouth[-1]!=mouth[-2]: w=mouth[-1]      # hold every shape two frames
    mouth.append(w)
# one 4 s clip per block; key lines choose the gesture, the rest rotates
B=n//120+1;clip=[None]*B
K=[(r'سليد|[Ss]lade|كومنت|كوممنت|كومبنت|السبسك|سبسكر|subscribe','cam'),(r'من عش|من 10','hype'),(r'رأ[يى] ?أ?نا|رأي ا?أ?نا|قلتلك|قلتلهم|نيج','present'),(r'فجأة|فجاة|وفقا|فرع|استنى|استنوا|كنت هديها','shock')]
for a,b,s in [q for q in json.load(open(js)) if q[0]<D-.2]:
    for r,c in K:
        if re.search(r,s):
            k=int(a*30)//120
            if (int(a*30)%120)>80 and k+1<B: k+=1
            if c=='cam' and clip[k]=='hype' and k+1<B: k+=1
            if clip[k] is None or c in('hype','cam'): clip[k]=c
            break
R=['idle','point','idle','present','point','idle'];j=0
for k in range(B):
    if clip[k] is None: clip[k]=R[j%6] if k else 'idle';j+=1
W=H=SQ+2*PAD
@functools.lru_cache(500)
def spr(c,m,p):
    im=cv2.resize(cv2.imread(f'{L}/{c}_{m}_{p:03d}.webp',cv2.IMREAD_UNCHANGED),(SQ,SQ),interpolation=cv2.INTER_AREA)
    can=np.zeros((H,W,4),np.uint8);can[PAD:PAD+SQ,PAD:PAD+SQ]=im
    al=can[...,3];hd=(al>40).astype(np.uint8)*255
    ol=cv2.GaussianBlur(cv2.dilate(hd,np.ones((5,5),np.uint8)),(0,0),.8)
    sh=cv2.resize(cv2.GaussianBlur(cv2.resize(hd,(W//4,H//4)),(0,0),4),(W,H)).astype(np.float32)*.55
    base=np.maximum(ol,sh.astype(np.uint8)).astype(np.float32)/255;a=al.astype(np.float32)/255
    A2=a+base*(1-a);rgb=can[...,:3]*(a/np.maximum(A2,1e-4))[...,None]
    return np.dstack([rgb,A2*255]).round().astype(np.uint8)
env=A.lowpass(rms,.3)
p=subprocess.Popen(['ffmpeg','-v','error','-y','-f','rawvideo','-pix_fmt','bgra','-s',f'{W}x{H}','-r','30','-i','-','-c:v','qtrle',out],stdin=subprocess.PIPE)
base=PAD+SQ*.935
for f in range(n):
    s=spr(clip[f//120],mouth[f] if mouth[f]!='B' or clip[f//120]=='idle' else 'D',(f%120)//2*2+1);k=1+.016*env[f]
    x=min(1,max(0,(f/30-t0)/.4));e=1+1.8*(x-1)**3+.8*(x-1)**2;q=min(1,max(0,(n/30-.1-f/30)/.35));dy=(1-e)*SQ+(1-q*q*(3-2*q))*SQ
    if dy>SQ-1: s=np.zeros_like(s)
    else: s=cv2.warpAffine(s,np.float32([[1,0,0],[0,k,base*(1-k)+dy]]),(W,H),flags=cv2.INTER_LINEAR)
    p.stdin.write(s.tobytes())
p.stdin.close();p.wait();print('HOST',out,os.path.getsize(out)//10**6,'MB',clip)
