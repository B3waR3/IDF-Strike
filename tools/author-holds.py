# Third-person weapon holds, posed in Blender on the operator with the real gun models.
#   blender --background --python tools/author-holds.py -- [tavor,m4,...] [--norender]
#
# For every weapon: the upper body is posed (spine, head, clavicles, arms with twist bones, fingers)
# so the hands wrap the gun's grip and handguard, preview renders go to tools/hold-prev/, and
# src/holdpose.js gets, per bone, the world-space rotation away from the file pose plus the gun's
# transform, all in game root space (+Y up, character faces +Z, its right is -X). The game rebuilds
# the local rotations from its own file pose, so Blender's bone axes never matter.
import bpy
import json
import math
import os
import re
import sys
from mathutils import Vector, Matrix, Quaternion

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rigkit import (ROOT, C3, CI, gb, bgv, q_game, rot_g, short, setup, load_operator, load_gun, remove_objects,
                    Rig, basis_q, fist_channel, solve_arm, curl_hand, to_list, q_list, add_marker)

PREV = os.path.join(ROOT, 'tools', 'hold-prev')
OUT_JS = os.path.join(ROOT, 'src', 'holdpose.js')
ARGS = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
ONLY = next((a.split(',') for a in ARGS if not a.startswith('--')), None)
RENDER = '--norender' not in ARGS
MARKERS = '--markers' in ARGS


# Same normalisation as src/models.js (gun frame: metres, muzzle -Z, +Y up, bbox centre at origin).
GUNS = {
    'tavor': dict(file='tavor', rotY=0, len=0.83, grip=(0, -0.06, 0.055), fore=(0, -0.02, -0.15), sightY=0.128, hide=['poly56_low_lambert1_0', 'poly8_low_lambert2_0']),
    'm4': dict(file='m4', rotY=math.pi, len=0.84, grip=(0, -0.05, 0.15), fore=(0, -0.05, -0.135), sightY=0.122),
    'm240': dict(file='m240', rotY=-math.pi / 2, len=1.24, grip=(0, -0.03, 0.29), fore=(0, 0.057, -0.165), sightY=0.172),
    'm24': dict(file='m24', rotY=math.pi, len=1.09, grip=(0, -0.03, 0.21), fore=(0, -0.02, -0.15), sightY=0.075),
    'sniper': dict(file='sniper', rotY=math.pi, len=1.22, grip=(0, -0.045, 0.24), fore=(0, -0.02, -0.22), sightY=0.1),
    'g28': dict(file='g28', rotY=math.pi / 2, len=1.08, grip=(0, -0.04, 0.2), fore=(0, -0.015, -0.18), sightY=0.11),
    'glock': dict(file='glock', rotY=-math.pi / 2, len=0.186, grip=(0, -0.03, 0.06), fore=(0, -0.03, 0.06), sightY=0.062),
    'jericho': dict(file='jericho', rotY=math.pi / 2, len=0.207, grip=(0, -0.03, 0.065), fore=(0, -0.03, 0.065), sightY=0.066),
}

# ---------------------------------------------------------------- pose parameters (game space)
# stance: degrees. yaw < 0 turns the chest to the character's right; lean > 0 bends forward;
#         head pitch > 0 looks down, roll > 0 tilts toward the right shoulder.
#         clavR / clavL: (x, y, z) degrees about game axes; y > 0 brings the right shoulder forward,
#         y < 0 the left one.
# butt:   where the stock's rear end sits, in the *file-pose* chest frame (follows the spine pose).
# Hands hold a handle given in the gun frame (+X gun's right, +Y up, -Z muzzle):
#   c = handle centre, axis = index-finger end -> little-finger end, palm = from the palm into
#   the handle. The file pose's fist already closes around a ~4.5 cm handle; that channel is
#   lined up with the handle. curl = per-finger (joint1, joint2, joint3) radians on top of the
#   file-pose fist (negative opens); thumb = (flex1, across-palm1, flex2, flex3).
RIFLE = dict(
    stance=dict(yaw=-18, lean=7, head_pitch=12, head_roll=10, head_yaw=12, clavR=(0, 8, -6), clavL=(0, -30, 0)),
    butt=(-0.16, 1.37, 0.05), butt_y=0.0, aim=(0.16, 0, 1),
    rPole=(-0.55, -0.8, -0.1), lPole=(0.35, -0.9, 0.15),
    rCurl=dict(Index=(-0.1, -0.05, 0.0), Mid=(0.0, -0.1, -0.05), Ring=(0.0, -0.1, -0.05), Pinky=(0.05, -0.05, 0.0)), rThumb=(0.0, 0.0, 0.0, 0.0),
    lCurl=dict(Index=(-0.15, -0.2, -0.1), Mid=(-0.15, -0.2, -0.1), Ring=(-0.12, -0.2, -0.1), Pinky=(-0.1, -0.15, -0.1)), lThumb=(0.0, 0.0, -0.1, -0.1),
)


def rifle(**kw):
    p = dict(RIFLE)
    p.update(kw)
    return p


AR_GRIP = dict(axis=(0, -0.83, 0.56), palm=(-0.85, 0, -0.5))
UNDER = dict(axis=(0, 0, 1), palm=(0.25, 1, 0))
PISTOL = dict(
    stance=dict(yaw=-4, lean=5, head_pitch=8, head_roll=3, head_yaw=4, clavR=(0, 14, -4), clavL=(0, -16, -4)),
    grip_at=(-0.04, 1.4, 0.4), aim=(0.03, 0, 1),
    rPole=(-0.55, -0.8, 0.0), lPole=(0.55, -0.8, 0.0),
    rCurl=dict(Index=(-0.25, -0.35, -0.2), Mid=(0.0, -0.05, 0.0), Ring=(0.0, -0.05, 0.0), Pinky=(0.05, 0.0, 0.0)), rThumb=(0.0, 0.0, -0.1, -0.1),
    lCurl=dict(Index=(-0.1, -0.15, -0.1), Mid=(-0.1, -0.15, -0.1), Ring=(-0.1, -0.15, -0.1), Pinky=(-0.05, -0.1, -0.05)), lThumb=(0.0, 0.0, -0.2, -0.2),
)


def pistol(**kw):
    p = dict(PISTOL)
    p.update(kw)
    return p


POSES = {
    'tavor': rifle(
        rHandle=dict(c=(0.0, -0.068, 0.06), axis=(0, -0.78, 0.62), palm=(-0.85, 0, -0.5)),
        lHandle=dict(c=(0.0, -0.01, -0.1), **UNDER),
    ),
    'm4': rifle(
        rHandle=dict(c=(0.0, -0.05, 0.152), **AR_GRIP),
        lHandle=dict(c=(0.0, 0.045, -0.055), **UNDER),
    ),
    'm240': rifle(
        butt=(-0.16, 1.37, 0.03),
        rHandle=dict(c=(0.0, -0.02, 0.28), axis=(0, -0.8, 0.6), palm=(-0.85, 0, -0.5)),
        lHandle=dict(c=(0.0, 0.07, 0.0), **UNDER),
    ),
    'm24': rifle(
        rHandle=dict(c=(0.0, -0.03, 0.21), axis=(0, -0.7, 0.7), palm=(-0.85, 0, -0.5)),
        lHandle=dict(c=(0.0, -0.005, 0.06), **UNDER),
    ),
    'sniper': rifle(
        rHandle=dict(c=(0.0, -0.045, 0.245), axis=(0, -0.9, 0.44), palm=(-0.85, 0, -0.5)),
        lHandle=dict(c=(0.0, -0.005, 0.07), **UNDER),
    ),
    'g28': rifle(
        rHandle=dict(c=(0.0, -0.04, 0.2), **AR_GRIP),
        lHandle=dict(c=(0.0, 0.04, -0.04), **UNDER),
    ),
    'glock': pistol(
        rHandle=dict(c=(0.0, -0.022, 0.045), axis=(0, -0.94, 0.33), palm=(-1, 0, -0.3)),
        lHandle=dict(c=(-0.032, -0.03, 0.03), axis=(0, -0.85, 0.5), palm=(1, 0, -0.25)),
    ),
    'jericho': pistol(
        rHandle=dict(c=(0.0, -0.025, 0.05), axis=(0, -0.93, 0.36), palm=(-1, 0, -0.3)),
        lHandle=dict(c=(-0.034, -0.033, 0.035), axis=(0, -0.85, 0.5), palm=(1, 0, -0.25)),
    ),
}


def gun_pose(p, size):
    # Gun frame -> game space: muzzle (-Z) along `aim`, stock's rear end at the posed pocket.
    f = Vector(p['aim']).normalized()
    up = Vector((0, 1, 0))
    x = up.cross(-f).normalized()
    y = (-f).cross(x).normalized()
    rot = Matrix((x, y, -f)).transposed()
    return rot, Vector((0, p.get('butt_y', 0.0), size.z / 2 - 0.005))


def pose_weapon(rig, gid, p, groot, size):
    rig.reset()
    st = p['stance']
    # Spine: blade toward the right and lean in; neck/head come back to look down the gun.
    for n, k in (('Spine01', 0.45), ('Spine02', 0.55)):
        rig.turn(n, rot_g((0, 1, 0), st['yaw'] * k) @ rot_g((1, 0, 0), st['lean'] * k))
    for n, k in (('NeckTwist01', 0.4), ('Head', 0.6)):
        rig.turn(n, rot_g((0, 1, 0), st['head_yaw'] * k) @ rot_g((1, 0, 0), st['head_pitch'] * k) @ rot_g((0, 0, 1), st['head_roll'] * k))
    for side in ('R', 'L'):
        cx, cy, cz = st[f'clav{side}']
        rig.turn(f'{side}_Clavicle', rot_g((1, 0, 0), cx) @ rot_g((0, 1, 0), cy) @ rot_g((0, 0, 1), cz))

    # Stock pocket (or, for pistols, the grip) rides on the posed chest.
    dq = rig.delta('Spine02')
    chest = lambda v: rig.wpos('Spine02') + dq @ (gb(v) - rig.def_pos['Spine02'])
    rot_gm, anchor = gun_pose(p, size)
    rot_b = C3 @ rot_gm @ CI
    if 'grip_at' in p:
        pos_b = chest(p['grip_at']) - rot_b @ (C3 @ Vector(p['rHandle']['c']))
    else:
        pos_b = chest(p['butt']) - rot_b @ (C3 @ anchor)
    groot.matrix_world = Matrix.LocRotScale(pos_b, rot_b.to_quaternion(), Vector((1, 1, 1)))
    bpy.context.view_layer.update()

    gw = groot.matrix_world
    to_w = lambda v: gw @ (C3 @ Vector(v))
    dir_w = lambda v: (rot_b @ (C3 @ Vector(v))).normalized()
    out = {}
    for side in ('R', 'L'):
        s = side.lower()
        h = p[f'{s}Handle']
        c_def, axis_def, into_def = fist_channel(rig, side)
        axis_t = dir_w(h['axis'])
        into_t = dir_w(h['palm'])
        into_t = (into_t - axis_t * into_t.dot(axis_t)).normalized()
        dq = (basis_q(axis_t, into_t) @ basis_q(axis_def, into_def).inverted()).normalized()
        hq = (dq @ rig.def_rot[f'{side}_Hand']).normalized()
        wrist = to_w(h['c']) - dq @ (c_def - rig.def_pos[f'{side}_Hand'])
        out[side] = solve_arm(rig, side, wrist, hq, gb(p[f'{s}Pole']))
        out[side]['target'] = to_w(h['c'])
        curl_hand(rig, side, p[f'{s}Curl'], p[f'{s}Thumb'])
    return out, gw


def render_views(sc, cam, rig, gid, gw, info):
    rg = bgv(info['R']['target'])
    lg = bgv(info['L']['target'])
    views = {
        'tp': ((-0.75, 1.85, -1.75), (0.0, 1.3, 0.55), 40),
        'front': ((0.25, 1.5, 2.3), (-0.05, 1.22, 0.1), 34),
        'side': ((-2.3, 1.42, 0.35), (0.0, 1.28, 0.3), 32),
        'top': ((-0.02, 3.0, 0.42), (-0.03, 1.3, 0.4), 30),
        'rhand': (tuple(rg + Vector((-0.42, 0.1, 0.22))), tuple(rg), 26),
        'rhand2': (tuple(rg + Vector((0.4, -0.2, 0.18))), tuple(rg), 26),
        'lhand': (tuple(lg + Vector((0.38, -0.12, 0.3))), tuple(lg), 26),
        'lhand2': (tuple(lg + Vector((-0.4, -0.25, 0.2))), tuple(lg), 26),
    }
    for name, (pos, tgt, fov) in views.items():
        cam.data.angle = math.radians(fov)
        cam.location = gb(pos)
        # Keep the camera's up near game +Y (Blender +Z) so stills read upright.
        cam.rotation_euler = (gb(tgt) - cam.location).to_track_quat('-Z', 'Y').to_euler()
        sc.render.filepath = os.path.join(PREV, f'{gid}-{name}.png')
        bpy.ops.render.render(write_still=True)


def main():
    os.makedirs(PREV, exist_ok=True)
    sc, cam = setup()
    arm = load_operator()
    rig = Rig(arm)
    data = {}
    if os.path.isfile(OUT_JS):
        txt = open(OUT_JS, encoding='utf-8').read()
        m = re.search(r'export const HOLDPOSE = (\{.*\});', txt, re.S)
        if m:
            data = json.loads(m.group(1))
    ids = [g for g in POSES if not ONLY or g in ONLY]
    for gid in ids:
        groot, objs, size = load_gun(GUNS[gid])
        p = POSES[gid]
        info, gw = pose_weapon(rig, gid, p, groot, size)
        for side in ('R', 'L'):
            i = info[side]
            print(f'{gid} {side}: miss={i["reach"]:.3f} pron={i["pron"]:.0f} upperRoll={i["roll"]:.0f}')
        # Only bones whose own (local) rotation changed; children that just follow are rebuilt in game.
        bones = {}
        for n, pb in rig.B.items():
            dq = rig.delta(n)
            pd = rig.delta(short(pb.parent.name)) if pb.parent else Quaternion()
            a = (pd.inverted() @ dq).angle
            if min(a, 2 * math.pi - a) > 1e-4:
                bones[n] = q_list(q_game(dq))
        gpos, grot, _ = gw.decompose()
        data[gid] = {
            'bones': bones,
            'gun': {'p': to_list(bgv(gpos)), 'q': q_list(q_game(grot))},
            'check': {n: to_list(bgv(rig.wpos(n)), 4) for n in ('R_Hand', 'L_Hand', 'R_Forearm', 'L_Forearm', 'Head')},
        }
        marks = []
        if MARKERS:
            marks = [add_marker('mk_r', info['R']['target'], (1, 0, 0, 1)), add_marker('mk_l', info['L']['target'], (0, 0.3, 1, 1))]
        if RENDER:
            render_views(sc, cam, rig, gid, gw, info)
        remove_objects(marks)
        remove_objects([o for o in [groot] + list(groot.children_recursive)])
    with open(OUT_JS, 'w', encoding='utf-8') as f:
        f.write('// Generated by tools/author-holds.py (Blender). Per weapon: world-space bone rotations away from\n')
        f.write('// the operator file pose, and the gun frame, in game root space. Do not edit by hand.\n')
        f.write('export const HOLDPOSE = ')
        json.dump(data, f, separators=(',', ':'))
        f.write(';\n')
    print('WROTE', OUT_JS, sorted(data))


main()
