#!/usr/bin/env python3
"""Generate original dramatic announcer clips using Piper and ffmpeg."""
import os, sys, subprocess, tempfile, wave, array, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.expanduser("~/rl-stats"))
import rl_tts

out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/rl-stats/sounds")
os.makedirs(out_dir, exist_ok=True)
clips = {
 "flawless_victory": ("Flawless victory!", 0.76),
 "fatality": ("Fatality!", 0.72),
 "babality": ("Babality!", 1.28),
 "finish_him": ("Finish him!", 0.73),
 "toasty": ("Toasty!", 0.90),
}
for name,(text,pitch) in clips.items():
 with tempfile.TemporaryDirectory() as td:
  src=os.path.join(td,"speech.wav")
  subprocess.run([rl_tts.PIPER_BIN,"--model",rl_tts.PIPER_MODEL,"--output_file",src,
                  "--length-scale","0.85"],input=(text+"\n").encode(),check=True,
                 stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
  with wave.open(src) as w: rate=w.getframerate()
  # Lower pitch, add bass, saturation and a short arena-style reverb.
  eq = "bass=g=5:f=150" if pitch < 1 else "treble=g=2"
  filt=(f"silenceremove=start_periods=1:start_threshold=-45dB,"
        f"asetrate={int(rate*pitch)},aresample=22050,"
        f"{eq},asoftclip=type=tanh,aecho=0.8:0.75:70|140|230:0.32|0.23|0.15,"
        f"apad=pad_dur=0.08")
  dst=os.path.join(out_dir,name+".wav")
  subprocess.run(["ffmpeg","-y","-v","error","-i",src,"-af",filt,"-t","2.2",
                  "-ac","1","-ar","22050","-c:a","pcm_s16le",dst],check=True)
  with wave.open(dst) as w:
   params=w.getparams(); a=array.array("h",w.readframes(w.getnframes()))
  # Trim excessive trailing silence.
  end=len(a)
  while end>0 and abs(a[end-1])<100:end-=1
  a=a[:min(len(a),end+220)]
  peak=max((abs(x) for x in a),default=1) or 1
  gain=24500/peak
  fade=min(len(a),550)
  for i in range(len(a)):
   f=min(1,(len(a)-1-i)/max(1,fade),i/80)
   a[i]=int(a[i]*gain*f)
  with wave.open(dst,"wb") as w:
   w.setparams(params);w.writeframes(a.tobytes())
  print(name,round(len(a)/params.framerate,2),"seconds",peak,os.path.getsize(dst))
