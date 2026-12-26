#!/usr/bin/env python3
"""Renders the three videos of the page from the trajectories of the paper's simulation code.

MuJoCo only draws here: the recorded poses are written into the scene, no physics is integrated.
Needs mujoco, imageio, imageio-ffmpeg and pillow, and the scene module leader_follower_sim.py.

  python3 tools/render_videos.py <folder with *.npz> <folder of leader_follower_sim.py> [formation ablation modelfree]

The .npz files hold t, p (n,3,3), p0 (n,3), eta (n,3,2) and err (n,3) of simulate():
  main.npz  Config()                             formation_demo.mp4
  full0.npz Config(seed=0)                       ablation_demo.mp4, left
  own0.npz  Config(seed=0, neighbours=False)     ablation_demo.mp4, right
  mf.npz    free_config()                        modelfree_demo.mp4
Rendering on the CPU: MUJOCO_GL=egl with the Mesa EGL vendor file.
"""
import os
import pathlib
import subprocess
import sys
import tempfile
from multiprocessing import get_context

import numpy as np

OUT = pathlib.Path(__file__).resolve().parent.parent / 'static' / 'videos'
FPS, W, H, CHUNKS = 25, 1280, 720, 8
LIGHT = 1.9                                                                       # the scene lights multiply the colors of upward faces
COLORS = [tuple(v / LIGHT for v in c) + (1.,) for c in ((.145, .49, .878), (.957, .447, .188), (0., .72, .58))]     # robots 1-3 as in the figures
TRAIL, STEP = 30., .2                                                             # visible trail and segment length [s]


def phase(te, start):
    return lambda t: ('initial policy with excitation signals' if t < 5 else 'excitation signals on, data are recorded' if t < te else 'excitation off, weights are being learned' if t < te + start else 'learned policy')


CLIPS = {
    'formation': dict(views=[('main', '')], t=(0, 120), speed=3, dist=5.5, phase=phase(65, 15)),
    'ablation': dict(views=[('full0', 'Critic with neighbour errors (proposed)'), ('own0', 'Critic of the own error only')], t=(50, 120), speed=2, dist=7.5, phase=phase(65, 15)),
    'modelfree': dict(views=[('mf', '')], t=(0, 160), speed=4, dist=5.5, phase=phase(105, 15)),
}


def chunk(a):
    name, src, sim, lo, hi, path = a
    sys.path.insert(0, sim)
    import imageio
    import mujoco
    import leader_follower_sim as lf
    from PIL import Image, ImageDraw, ImageFont
    lf.AGENT_COLORS[:] = COLORS
    c = CLIPS[name]
    w = W // len(c['views'])
    model = mujoco.MjModel.from_xml_string(lf.build_mjcf())
    data = mujoco.MjData(model)
    renderer = mujoco.Renderer(model, height=H, width=w, max_geom=model.ngeom + 4 * int(TRAIL / STEP + 2) + 50)
    font = {s: ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans' + b + '.ttf', s) for s, b in ((21, '-Bold'), (17, ''))}
    adr = lambda n: model.jnt_qposadr[mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, n)]
    cam = mujoco.MjvCamera()
    cam.type, cam.distance, cam.elevation, cam.azimuth = mujoco.mjtCamera.mjCAMERA_FREE, c['dist'], -89.9, 90
    views = []
    for key, title in c['views']:
        d = dict(np.load(os.path.join(src, key + '.npz')))
        d['spin'] = np.cumsum(d['eta'][:, :, 0], axis=0) * (d['t'][1] - d['t'][0]) / lf.WHEEL_RADIUS
        views.append((d, title))

    def line(scene, xy, rgba):
        for a, b in zip(xy[:-1], xy[1:]):
            g = scene.geoms[scene.ngeom]
            mujoco.mjv_initGeom(g, mujoco.mjtGeom.mjGEOM_CAPSULE, np.zeros(3), np.zeros(3), np.eye(3).flatten(), np.array(rgba, dtype=np.float32))
            mujoco.mjv_connector(g, mujoco.mjtGeom.mjGEOM_CAPSULE, .015, np.array([*a, .004]), np.array([*b, .004]))
            scene.ngeom += 1

    out = imageio.get_writer(path, fps=FPS, codec='libx264', quality=None, macro_block_size=None, ffmpeg_params=['-crf', '26', '-preset', 'slow'])
    for f in range(lo, hi):
        t = c['t'][0] + f * c['speed'] / FPS
        frame = Image.new('RGB', (W, H))
        for v, (d, title) in enumerate(views):
            k = min(int(round(t / (d['t'][1] - d['t'][0]))), len(d['t']) - 1)
            p, p0 = d['p'][k], d['p0'][k]
            for n, q in zip(('x', 'y', 'yaw'), p0):
                data.qpos[adr('leader_' + n)] = q
            data.qpos[adr('leader_ring')] = f * .12
            for i in range(3):
                for n, q in zip(('x', 'y', 'yaw', 'wheelL', 'wheelR'), (*p[i], d['spin'][k, i], d['spin'][k, i])):
                    data.qpos[adr(f'f{i}_{n}')] = q
            mujoco.mj_forward(model, data)
            cam.lookat[:] = [p0[0], .5 * p0[1], 0]
            renderer.update_scene(data, camera=cam)
            s = lf.init_live_edges(renderer.scene)
            lf.update_live_edges(renderer.scene, s, p0[:2], p[:, :2])
            n = round(STEP / (d['t'][1] - d['t'][0]))
            idx = np.r_[np.arange(k // n * n, max(0, k - round(TRAIL / STEP) * n), -n)[::-1], k] if k else [0]
            line(renderer.scene, d['p0'][idx, :2], lf.LEADER_COLOR)
            for i in range(3):
                line(renderer.scene, d['p'][idx, i, :2], COLORS[i])
            frame.paste(Image.fromarray(renderer.render()), (v * w, 0))
            e = d['err'][k].max()
            draw = ImageDraw.Draw(frame, 'RGBA')
            rows = ([(title, 21)] if title else []) + [(f't = {t:.0f} s   ({c["speed"]}× speed)', 21 if not title else 17), (c['phase'](t), 17),
                                                       ('largest position error ' + (f'{e * 1e3:.0f} mm' if e < .1 else f'{e:.2f} m'), 17)]
            draw.rectangle([v * w + 14, 14, v * w + 14 + (500 if title else 430), 26 + 29 * len(rows)], fill=(10, 18, 34, 175))
            for r, (s_, size) in enumerate(rows):
                draw.text((v * w + 28, 22 + 29 * r), s_, font=font[size], fill='white')
        if len(views) == 2:
            ImageDraw.Draw(frame).line([(w, 0), (w, H)], fill='white', width=3)
        out.append_data(np.asarray(frame))
    out.close()


def main():
    src, sim, names = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), sys.argv[3:] or list(CLIPS)
    import imageio_ffmpeg
    for name in names:
        c = CLIPS[name]
        n = int((c['t'][1] - c['t'][0]) / c['speed'] * FPS) + 1
        cut = np.linspace(0, n, CHUNKS + 1).astype(int)
        with tempfile.TemporaryDirectory() as tmp:
            parts = [os.path.join(tmp, f'{k}.mp4') for k in range(CHUNKS)]
            with get_context('spawn').Pool(CHUNKS) as p:
                p.map(chunk, [(name, src, sim, a, b, f) for a, b, f in zip(cut[:-1], cut[1:], parts)], chunksize=1)
            lst = os.path.join(tmp, 'list.txt')
            pathlib.Path(lst).write_text(''.join(f"file '{f}'\n" for f in parts))
            out = OUT / f'{name}_demo.mp4'
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', '-movflags', '+faststart', str(out)], check=True)
        print(f'{out.name}: {n} frames, {n / FPS:.0f} s, {out.stat().st_size / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
