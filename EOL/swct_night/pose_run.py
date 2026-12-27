"""SWCT night study: pose for one camera over a time window, from the CMS .ts recordings (read-only).
Usage: pose_run.py <cam_id> <YYYY-MM-DD> <HH:MM:SS from> <HH:MM:SS to> <out.jsonl>
Env: THR (torch threads, default 2), FPS (default 8), CROP "x0,y0,x1,y1" (default 0,0,704,576).
Output: one JSON line per analysed frame: {"t": epoch s, "p": [{"b": box, "k": 17 x [x, y, conf]}]} in full-frame pixels."""
import sys, os, json, glob, re, subprocess, time, datetime as dt
THR = int(os.getenv("THR", "2"))
os.environ.setdefault("OMP_NUM_THREADS", str(THR))
os.environ["CUDA_VISIBLE_DEVICES"] = ""          # CPU only: the GPU belongs to the CMS recorders
import numpy as np, torch
torch.set_num_threads(THR)
from ultralytics import YOLO
import ultralytics.utils as _u
_u.NUM_THREADS = THR                             # Ultralytics otherwise resets torch to 8 threads
V = "/run/media/server/3ad0fece-b7bc-48b1-8f24-d21bb5153735/eol-data/videos"
MODEL = "/run/media/server/5b4e6f01-4c04-4bc3-b34e-b0df376c067f/server backup/D DRIVE/EOL/EOL/swct_live/models/yolo11n-pose.pt"
cam, d, t_from, t_to, out = sys.argv[1:6]
FPS = float(os.getenv("FPS", "8"))
x0, y0, x1, y1 = (int(v) for v in os.getenv("CROP", "0,0,704,576").split(","))
cw, ch = x1 - x0, y1 - y0
day = dt.date.fromisoformat(d)
a = dt.datetime.combine(day, dt.time.fromisoformat(t_from)).timestamp()
b = dt.datetime.combine(day, dt.time.fromisoformat(t_to)).timestamp()
files = sorted((int(re.search(r"_(\d{13})\.ts$", f).group(1)) / 1000, f) for f in glob.glob(f"{V}/cam_{cam}_*.ts"))
files = [(st, f) for i, (st, f) in enumerate(files) if st < b and (i + 1 == len(files) or files[i + 1][0] > a)]
if not files:
    print("no recording for", cam, d, t_from, t_to); sys.exit(2)
model = YOLO(MODEL)
tmp = out + ".part"; fo = open(tmp, "w"); n = 0; t0 = time.time()
for st, f in files:
    s = max(0.0, a - st); e = b - st
    if e <= s: continue
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "2", "-ss", f"{s:.3f}", "-i", f, "-t", f"{e - s:.3f}",
           "-vf", f"fps={FPS},crop={cw}:{ch}:{x0}:{y0}", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    i = 0
    while True:
        buf = p.stdout.read(cw * ch * 3)
        if len(buf) < cw * ch * 3: break
        img = np.frombuffer(buf, np.uint8).reshape(ch, cw, 3)
        t = st + s + i / FPS; i += 1
        if torch.get_num_threads() != THR: torch.set_num_threads(THR)
        r = model.predict(img, imgsz=640, conf=0.25, verbose=False, device="cpu")[0]
        people = []
        if r.keypoints is not None and len(r.boxes):
            for bx, kp, kc in zip(r.boxes.xyxy.tolist(), r.keypoints.xy.tolist(), r.keypoints.conf.tolist()):
                people.append({"b": [round(bx[0] + x0), round(bx[1] + y0), round(bx[2] + x0), round(bx[3] + y0)],
                               "k": [[round(x + x0), round(y + y0), round(c, 2)] for (x, y), c in zip(kp, kc)]})
        fo.write(json.dumps({"t": round(t, 3), "p": people}, separators=(",", ":")) + "\n"); n += 1
        if n % 1600 == 0:
            fo.flush(); print(cam, n, dt.datetime.fromtimestamp(t).strftime("%H:%M:%S"), f"{time.time() - t0:.0f}s", flush=True)
    p.wait()
fo.close(); os.replace(tmp, out)
print("done", cam, n, "frames", f"{time.time() - t0:.0f}s", flush=True)
