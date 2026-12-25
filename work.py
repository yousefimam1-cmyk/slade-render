import json,os,subprocess,sys,tarfile
import numpy as np
sys.path.insert(0,'drive'); import drive_fetch as D
P=json.load(open('plan/current.json')); it=[x for x in P['items'] if x['key']==sys.argv[1]][0]; mode=P['mode']; K=it['key']
sh=lambda *a:subprocess.run(a,check=True)
if it.get('fid'): D.get(it['fid'],'src.mp4')
else: sh('curl','-fsSL','--retry','4','-o','src.mp4',it['url'])
os.makedirs('out',exist_ok=True); os.makedirs('w',exist_ok=True)
pr=json.loads(subprocess.run(['ffprobe','-v','error','-show_entries','format=duration:stream=index,codec_type,width,height,r_frame_rate','-of','json','src.mp4'],capture_output=True,text=True).stdout)
dur=float(pr['format']['duration']); na=sum(s['codec_type']=='audio' for s in pr['streams'])
def pcm(tr): return np.frombuffer(subprocess.run(['ffmpeg','-v','error','-i','src.mp4','-map',f'0:a:{tr}','-ac','1','-ar','16000','-f','s16le','-'],capture_output=True).stdout,np.int16)
if mode=='mic':
    from faster_whisper import WhisperModel
    m=WhisperModel('large-v3',device='cpu',compute_type='int8',cpu_threads=4); res={}
    for t in (0,2):
        a=pcm(t).astype(np.float32)/32768
        g,_=m.transcribe(a,language='ar',word_timestamps=True,vad_filter=True,beam_size=5,condition_on_previous_text=False,initial_prompt='ستريم جيمنج بالمصري. Slade, ميشو, ميزور, فادي, بوب.')
        res[t]=[dict(s=round(x.start,2),e=round(x.end,2),t=x.text.strip(),p=round(x.avg_logprob,2)) for x in g]
    json.dump(res,open('mic.json','w'),ensure_ascii=False); D.seal('mic.json',f'out/mic-{K}.sealed')
elif mode=='scan':
    loud={}
    for t in range(na):
        a=pcm(t); n=len(a)//8000; r=np.sqrt((a[:n*8000].reshape(n,8000).astype(np.float32)**2).mean(1)+1e-3); loud[t]=[round(float(x)) for x in 20*np.log10(r/32768)]
        if t==0: A=a.astype(np.float32)/32768
    from faster_whisper import WhisperModel
    m=WhisperModel('large-v3-turbo',device='cpu',compute_type='int8',cpu_threads=4)
    S=[]
    for o in range(0,len(A),16000*1200):
        g,_=m.transcribe(A[o:o+16000*1200],language='ar',word_timestamps=True,vad_filter=True,beam_size=5,condition_on_previous_text=False,initial_prompt='ستريم جيمنج بالمصري. Slade, ميشو, ميزور, فادي, بوب.')
        for s in g: S.append(dict(s=round(s.start+o/16000,2),e=round(s.end+o/16000,2),t=s.text.strip(),p=round(s.avg_logprob,2),w=[[round(w.start+o/16000,2),round(w.end+o/16000,2),w.word] for w in s.words or []]))
    json.dump(dict(key=K,name=it.get('name'),probe=pr,dur=dur,loud=loud,segs=S),open('w/scan.json','w'),ensure_ascii=False)
    step=max(10,dur/144); n=int(dur/step)
    for i in range(0,n,36):
        t0=i*step; sh('ffmpeg','-v','error','-y','-ss',str(t0),'-t',str(36*step),'-i','src.mp4','-vf',f'fps=1/{step},scale=320:-2,tile=6x6','-frames:v','1','-q:v','5',f'w/sheet{i//36}.jpg')
    json.dump(dict(step=step),open('w/sheet.json','w'))
    for j,f in enumerate((.2,.6)): sh('ffmpeg','-v','error','-y','-ss',str(dur*f),'-i','src.mp4','-frames:v','1','-q:v','3',f'w/frame{j}.jpg')
    with tarfile.open('x.tar','w') as t: t.add('w',arcname=K)
    D.seal('x.tar',f'out/scan-{K}.sealed')
else:
    from faster_whisper import WhisperModel
    m=WhisperModel('large-v3',device='cpu',compute_type='int8',cpu_threads=4)
    PR='ستريم جيمنج بالمصري. Slade, ميشو, ميزور, فادي, بوب.'
    for cid,ss,d in it['cuts']:
        if not P.get('tr_only'):
            sh('ffmpeg','-v','error','-y','-ss',str(ss),'-t',str(d),'-i','src.mp4','-map','0:v:0','-map','0:a','-vf',"scale='min(1920,iw)':-2",'-c:v','libx264','-preset','veryfast','-crf','19','-maxrate','14M','-bufsize','28M','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k',f'{cid}.mp4')
            D.seal(f'{cid}.mp4',f'out/cut-{cid}.sealed')
        res={}
        for t in range(na):
            a=np.frombuffer(subprocess.run(['ffmpeg','-v','error','-ss',str(ss),'-t',str(d),'-i','src.mp4','-map',f'0:a:{t}','-ac','1','-ar','16000','-f','s16le','-'],capture_output=True).stdout,np.int16).astype(np.float32)/32768
            if len(a)<8000 or float(np.sqrt((a**2).mean()))<1e-4: continue
            g,_=m.transcribe(a,language='ar',word_timestamps=True,vad_filter=True,beam_size=5,condition_on_previous_text=False,initial_prompt=PR)
            res[t]=[dict(s=round(x.start,2),e=round(x.end,2),t=x.text.strip(),p=round(x.avg_logprob,2),w=[[round(w.start,2),round(w.end,2),w.word,round(w.probability,2)] for w in x.words or []]) for x in g]
        json.dump(res,open('tr.json','w'),ensure_ascii=False); D.seal('tr.json',f'out/tr-{cid}.sealed')
