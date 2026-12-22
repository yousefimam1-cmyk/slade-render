# render_loops.py (needs bpy, see cloud/avatar_setup.sh; about 1 h for the full set, then convert the PNGs to webp in slade3d/loops)
# usage: render_loops.py out clips mouths [first last step] : periodic 4 s loops of 3D Slade (120 frames@30, rendered on twos). every clip starts and ends in the same idle pose
import sys,os,time,json,math
S=os.path.dirname(os.path.abspath(__file__));sys.path.insert(0,S)
import animate as A,bpy,numpy as np
out,clips,mouths=sys.argv[1],sys.argv[2].split(','),sys.argv[3].split(',');lim=[int(x) for x in sys.argv[4:7]] or [1,120,2]
DEF={'idle':('idle','neutral'),'happy':('idle','happy'),'shock':('idle','shock'),'point':('point_left','neutral'),'present':('present','happy'),'hype':('hype','hype'),'cam':('finger_point_cam','smug')}
n=120;p=np.arange(n)/n;TP=2*np.pi;t=np.arange(n)/30
SN=lambda k,ph:np.sin(TP*(k*p+ph))
PJ=json.load(open(S+'/poses.json'))["poses"]
def build(clip):
    pose,ex=DEF[clip];E=A.EXPR[ex]
    w=np.clip(np.minimum((t-.1)/.2,(3.75-t)/.2),0,1);w=w*w*(3-2*w)
    if clip=='idle': w=np.zeros(n)
    sh={k:np.zeros(n) for k in A.CTRL}
    for k,v in E['w'].items(): sh[k]=w*v
    sh['brow_up_L']=np.clip(sh['brow_up_L']+.12+.12*SN(2,.1),0,1);sh['brow_up_R']=np.clip(sh['brow_up_R']+.1+.1*SN(2,.15),0,1)
    bl=np.zeros(n)
    for f0 in ({'idle':(34,86),'happy':(70,),'shock':(6,104)}.get(clip,(60,))):
        for k,v in enumerate([.45,1,1,.85,.35,.1]): bl[f0+k]=v
    sh['blink_L']=sh['blink_R']=bl
    yaw=-4+5*SN(1,.05)+2.6*SN(3,.3)+w*E['head'][0];pit=2.2*SN(2,.2)+1.5*SN(5,.6)+w*E['head'][1];rol=2*SN(1,.4)+1*SN(2,.7)+w*E['head'][2]
    B={}
    def rot(y=0,q=0,r=0):
        a=np.zeros((n,3));a[:,A.AXES['yaw']]=y;a[:,A.AXES['pitch']]=q;a[:,A.AXES['roll']]=r;return np.radians(a)
    B['root']=rot(-12+.4*SN(1,.2),0,.3*SN(1,.6));B['spine']=rot(.35*yaw,.8*SN(1,0)+.5*SN(2,.3),.7*SN(1,.55))
    B['neck']=rot(.4*yaw,.4*pit,.4*rol);B['head']=rot(.6*yaw,.6*pit,.6*rol);B['eye_L']=B['eye_R']=rot(-.8*(yaw+4)+8,-.8*pit)
    for i,c in enumerate(('mic','cable_1','cable_2','cable_3')): B[c]=rot(0,.8*(i+1)*SN(3,.5-.05*i),.8*(i+1)*SN(3,.2-.05*i))
    P=A.solve_poses([dict(t=0,pose='idle')]+([dict(t=.1,pose=pose),dict(t=3.55,pose='idle')] if pose!='idle' else []),PJ,n)
    return dict(n=n,bone=B,shape=sh,pose=P)
for c in clips:
  for m in mouths:
    s=build(c)
    for k in A.MOUTHS: s['shape'][k]=np.full(n,1. if k=='mouth_'+m else 0.)
    bpy.ops.wm.open_mainfile(filepath=S+'/slade.blend');sc=bpy.context.scene;arm=A.apply_and_key(bpy,s);A.set_engine(sc)
    sc.eevee.taa_render_samples=int(os.environ.get('SMP','2'));sc.eevee.use_raytracing=False;sc.eevee.use_shadows=os.environ.get('SH','0')=='1'
    r=sc.render;r.resolution_x=r.resolution_y=int(os.environ.get('RES','720'));r.resolution_percentage=100;r.film_transparent=True
    r.image_settings.file_format='PNG';r.image_settings.color_mode='RGBA';r.use_overwrite=False;r.use_persistent_data=True;r.use_compositing=os.environ.get('CMP','1')=='1'
    os.makedirs(out,exist_ok=True);r.filepath=f'{os.path.abspath(out)}/{c}_{m}_###'
    sc.frame_start,sc.frame_end,sc.frame_step=lim;z=time.time();bpy.ops.render.render(animation=True);print('LIB',c,m,round(time.time()-z,1),flush=True)
