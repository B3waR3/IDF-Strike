# Third-person karambit hold and emotes, posed in Blender on the operator with the real knife model.
#   blender --background --python tools/author-gestures.py -- [knife,salute,...] [--norender] [--probe]
#
# Every key is a whole upper-body pose built from the operator's file pose: spine, neck and head
# turns, each arm solved onto a wrist target with the hand turned to a finger direction and palm
# normal, and the fingers shaped from the CC open hand (glTF local identity) or the file-pose fist.
# Prone keys are posed on a body laid down the way characters.js lays it down (tilted 1.5 rad onto
# its front, knees bent, planted on the ground), so they land the same in game. Preview sheets go to
# tools/gesture-prev/, and src/gestures.js gets, per key, each bone's world-space turn away from the
# file pose, in game root space (+Y up, character faces +Z, its right is -X).
import bpy
import json
import math
import os
import sys
import tempfile
import numpy as np
from mathutils import Vector, Matrix, Quaternion

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rigkit import (ROOT, C3, CI, gb, bgv, q_game, q_blend, rot_g, short, setup, load_operator, load_gun,
                    mesh_points, Rig, basis_q, hand_frame, solve_arm, to_list, q_list, gltf_rotations)

PREV = os.path.join(ROOT, 'tools', 'gesture-prev')
OUT_JS = os.path.join(ROOT, 'src', 'gestures.js')
ARGS = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
ONLY = next((a.split(',') for a in ARGS if not a.startswith('--')), None)
RENDER = '--norender' not in ARGS
PROBE = '--probe' in ARGS

KARAMBIT = dict(file='karambit', rotY=0, scale=1)
FINGERS = ('Index', 'Mid', 'Ring', 'Pinky')
# characters.js prone: model.rotation.x = 1.5, model.position.z = -0.25, knees bent 0.5 rad, feet
# -0.25 rad, Spine1 -0.45 and Head -1.25 about the model's X axis, then planted on the feet, hips,
# chest and head, and lifted 3 cm.
PRONE_TILT = 1.5


# ---------------------------------------------------------------- scene and body
class Body:
    def __init__(self, arm):
        self.arm = arm
        self.m0 = arm.matrix_world.copy()
        self.open = {}
        for n, (loc, pw) in gltf_rotations().items():
            self.open[n] = q_blend(pw @ loc.inverted() @ pw.inverted())
        self.rig = Rig(arm)
        # The glTF importer also adds a bone-display icosphere; only the skinned meshes are the body.
        meshes = [o for o in bpy.data.objects if o.type == 'MESH' and o.parent == arm]
        for o in bpy.data.objects:
            if o.type == 'MESH' and o.parent != arm:
                o.hide_render = True
        self.meshes = meshes
        pts = mesh_points(meshes)
        self.floor = min(p.z for p in pts)
        self.sole = (self.rig.wpos('L_Foot').z - self.floor)
        self.prone = False
        self.tilt = Quaternion()

    def stand(self):
        self.rig.reset()
        self.arm.matrix_world = self.m0
        bpy.context.view_layer.update()
        self.rig = Rig(self.arm)
        self.prone = False
        self.tilt = Quaternion()
        return self.rig

    def lie(self):
        # Lay the file pose down as the game does, then plant it, so prone keys start from the
        # same body the game draws.
        self.rig.reset()
        self.tilt = rot_g((1, 0, 0), math.degrees(PRONE_TILT))
        place = lambda dy: Matrix.Translation(gb((0, dy, -0.25))) @ self.tilt.to_matrix().to_4x4() @ self.m0
        self.arm.matrix_world = place(0)
        bpy.context.view_layer.update()
        self.rig = Rig(self.arm)
        self.prone_base()
        samples = [('L_Foot', self.sole), ('R_Foot', self.sole), ('Hip', 0.1), ('Spine02', 0.11), ('Head', 0.13)]
        low = min(bgv(self.rig.wpos(n)).y - d for n, d in samples)
        self.rig.reset()
        self.arm.matrix_world = place(-low + 0.03)
        bpy.context.view_layer.update()
        self.rig = Rig(self.arm)
        self.prone_base()
        self.prone = True
        return self.rig

    def prone_base(self):
        X = self.tilt @ gb((1, 0, 0))
        r = self.rig
        for s in ('L', 'R'):
            r.turn(f'{s}_Calf', Quaternion(X, 0.5))
            r.turn(f'{s}_Foot', Quaternion(X, -0.25))
        r.turn('Spine01', Quaternion(X, -0.45))
        r.turn('Head', Quaternion(X, -1.25))

    def export(self, n):
        # World-space turn away from the file pose, with the prone lay-down taken back out, in game axes.
        d = self.rig.delta(n)
        return q_game((self.tilt.inverted() @ d @ self.tilt).normalized())

    def model_pos(self, n):
        # Bone position in the upright model frame (what the game measures at load).
        p = self.rig.wpos(n)
        m = self.arm.matrix_world @ self.m0.inverted()
        return bgv(m.inverted() @ p)


def flex_axis(rig, side):
    # Hand's across axis, signed so a positive turn bends a finger toward the palm (file pose).
    along, palm = hand_frame(rig, side)
    d = rig.def_pos
    across = (d[f'{side}_Pinky1'] - d[f'{side}_Index1']).normalized()
    across = (across - along * across.dot(along)).normalized()
    return across if across.cross(along).dot(palm) > 0 else -across


def shape_hand(body, side, spec):
    """spec: open (0 fist .. 1 CC open hand) for the four fingers, `index_open`, `thumb_open`;
    curl = (j1, j2, j3) radians toward the palm on top (negative straightens), `index_curl`,
    per-finger overrides `curls`; spread = radians each finger fans away from the middle finger;
    thumb = (flex1, across, flex2, flex3) as in rigkit.curl_hand."""
    rig = body.rig
    hd = f'{side}_Hand'
    dq = rig.delta(hd)
    o4 = spec.get('open', 0.0)
    for f in FINGERS + ('Thumb',):
        a = spec.get('thumb_open', o4) if f == 'Thumb' else spec.get('index_open', o4) if f == 'Index' else o4
        for i in (1, 2, 3):
            n = f'{side}_{f}{i}'
            par = short(rig.B[n].parent.name)
            q = Quaternion().slerp(body.open[n], a) if a else Quaternion()
            rig.set_wrot(n, rig.delta(par) @ q @ rig.def_rot[n])
    axis = dq @ flex_axis(rig, side)
    along, palm = hand_frame(rig, side)
    palm_w = dq @ palm
    curls = spec.get('curls', {})
    for f in FINGERS:
        c = curls.get(f) or (spec.get('index_curl') if f == 'Index' and 'index_curl' in spec else spec.get('curl', (0, 0, 0)))
        sp = spec.get('spread', 0.0) * {'Index': -1, 'Mid': 0, 'Ring': 1, 'Pinky': 2}[f] * (1 if side == 'R' else -1)
        if sp:
            rig.turn(f'{side}_{f}1', Quaternion(palm_w, sp))
        for i, ang in enumerate(c, 1):
            if ang:
                rig.turn(f'{side}_{f}{i}', Quaternion(axis, ang))
    flex1, opp, flex2, flex3 = spec.get('thumb', (0, 0, 0, 0))
    t1, t2, t3 = (f'{side}_Thumb{i}' for i in (1, 2, 3))
    tdir = (rig.wpos(t2) - rig.wpos(t1)).normalized()
    t_axis = tdir.cross(palm_w).normalized()
    if opp:
        rig.turn(t1, Quaternion(palm_w, opp * (1 if side == 'R' else -1)))
    if flex1:
        rig.turn(t1, Quaternion(t_axis, flex1))
    for n, ang in ((t2, flex2), (t3, flex3)):
        if ang:
            rig.turn(n, Quaternion(t_axis, ang))


def fingertip(rig, side, f='Index'):
    a, b = rig.wpos(f'{side}_{f}2'), rig.wpos(f'{side}_{f}3')
    return b + (b - a).normalized() * 0.024


# ---------------------------------------------------------------- posing
# Torso turns are in the body's own axes (degrees): X = the character's left, Y = up the spine,
# Z = out of the chest. spine = (yaw, lean, roll) shared over the waist and both spine bones (lean > 0
# bends forward, roll > 0 drops the right shoulder); head = (yaw, pitch, roll) over neck and head
# (pitch > 0 looks down); clavR / clavL = (x, y, z) shoulder turns (z < 0 lifts the right shoulder).
# Arm targets and hand directions are in root space (game axes, ground at y = 0 standing or lying).
def body_rot(body, axis, deg):
    return Quaternion((body.tilt @ gb(axis)).normalized(), math.radians(deg))


def torso(body, spec):
    rig = body.rig
    yaw, lean, roll = spec.get('spine', (0, 0, 0))
    for n, k in (('Waist', 0.2), ('Spine01', 0.35), ('Spine02', 0.45)):
        rig.turn(n, body_rot(body, (0, 1, 0), yaw * k) @ body_rot(body, (1, 0, 0), lean * k) @ body_rot(body, (0, 0, 1), roll * k))
    hy, hp, hr = spec.get('head', (0, 0, 0))
    for n, k in (('NeckTwist01', 0.4), ('Head', 0.6)):
        rig.turn(n, body_rot(body, (0, 1, 0), hy * k) @ body_rot(body, (1, 0, 0), hp * k) @ body_rot(body, (0, 0, 1), hr * k))
    for side in ('R', 'L'):
        cx, cy, cz = spec.get(f'clav{side}', (0, 0, 0))
        rig.turn(f'{side}_Clavicle', body_rot(body, (1, 0, 0), cx) @ body_rot(body, (0, 1, 0), cy) @ body_rot(body, (0, 0, 1), cz))


def hand_rot(rig, side, along, palm):
    along_t = gb(along).normalized()
    palm_t = gb(palm)
    palm_t = (palm_t - along_t * palm_t.dot(along_t)).normalized()
    along_d, palm_d = hand_frame(rig, side)
    dq = basis_q(along_t, palm_t) @ basis_q(along_d, palm_d).inverted()
    return (dq @ rig.def_rot[f'{side}_Hand']).normalized()


def place_arm(body, side, a):
    """a: wrist (root space) or tip (where the `finger` tip goes), along / palm (finger direction and
    palm normal), pole (which way the elbow points), hand (shape_hand spec)."""
    rig = body.rig
    hq = hand_rot(rig, side, a['along'], a['palm'])
    pole = gb(a['pole'])
    if 'tip' in a:
        target = gb(a['tip'])
        wrist = target - gb(a['along']).normalized() * 0.17
        for _ in range(4):
            solve_arm(rig, side, wrist, hq, pole)
            shape_hand(body, side, a['hand'])
            wrist = wrist + (target - fingertip(rig, side, a.get('finger', 'Index')))
    else:
        wrist = gb(a['wrist'])
    info = solve_arm(rig, side, wrist, hq, pole)
    shape_hand(body, side, a['hand'])
    return info


def legs(body, spec):
    # Lying down: extra knee bend (radians, about the model's X axis) per side on top of the prone base.
    X = body.tilt @ gb((1, 0, 0))
    for side in ('L', 'R'):
        k = spec.get(f'knee{side}', 0)
        if k:
            body.rig.turn(f'{side}_Calf', Quaternion(X, k))


def pose(body, spec):
    body.lie() if spec.get('prone') else body.stand()
    body.base = capture(body)
    torso(body, spec)
    out = {}
    for side in ('R', 'L'):
        if side in spec:
            out[side] = place_arm(body, side, spec[side])
    legs(body, spec)
    return out


# ---------------------------------------------------------------- karambit
class Knife:
    def __init__(self):
        self.root, objs, _ = load_gun(KARAMBIT)
        self.objs = objs
        pts = [bgv(p) for p in mesh_points(objs)]  # gun frame (game axes), root at identity
        ring = [p for p in pts if p.y > 0.058]
        self.ring = sum(ring, Vector()) / len(ring)
        handle = [p for p in pts if -0.045 < p.y < 0.05]
        self.handle_c = sum(handle, Vector()) / len(handle)
        print('knife ring centre', to_list(self.ring, 4), 'handle centre', to_list(self.handle_c, 4))
        self.in_hand = None

    def grip(self, body, side='R'):
        # Index finger through the ring, the handle down the fist channel (middle, ring and little
        # fingers), the claw out under the little finger curving the way the knuckles face.
        rig = body.rig
        P = lambda n: rig.wpos(f'{side}_{n}')
        w = P('Hand')
        chan = {}
        for f in FINGERS:
            palm_pt = w + (P(f'{f}1') - w) * 0.6
            chan[f] = (palm_pt + (P(f'{f}2') + P(f'{f}3')) * 0.5) * 0.5
        ring_t = P('Index1').lerp(P('Index2'), 0.45)
        down = (chan['Pinky'] - chan['Mid']).normalized()
        knuckles = (P('Mid1') - w).normalized()
        into = ((chan['Mid'] + chan['Ring']) * 0.5 - (w + (P('Mid1') - w) * 0.6))
        y_w = -down
        x_w = (into - y_w * into.dot(y_w)).normalized()
        z_w = x_w.cross(y_w)
        if z_w.dot(knuckles) > 0:  # the claw (-Z) has to curve toward the knuckles
            x_w, z_w = -x_w, -z_w
        R = Matrix((x_w, y_w, z_w)).transposed()  # gun frame (game axes) -> Blender world
        t = ring_t - R @ self.ring
        self.set_world(R, t)
        bpy.context.view_layer.update()
        hand = rig.B[f'{side}_Hand']
        hand_w = self.arm_matrix(body) @ hand.matrix
        self.in_hand = hand_w.inverted() @ self.root.matrix_world
        for f in ('Mid', 'Ring', 'Pinky'):
            # Distance from each finger's channel point to the handle's centre line.
            c = R.inverted() @ (chan[f] - t)
            print(f'  {f}: off handle line {math.hypot(c.x - self.handle_c.x, c.z - self.handle_c.z):.3f} at y={c.y:.3f}')

    def arm_matrix(self, body):
        return body.arm.matrix_world

    def set_world(self, R, t):
        self.root.matrix_world = Matrix.Translation(t) @ (R @ CI).to_4x4()

    def follow(self, body, side='R'):
        hand = body.rig.B[f'{side}_Hand']
        self.root.matrix_world = self.arm_matrix(body) @ hand.matrix @ self.in_hand
        bpy.context.view_layer.update()

    def frame(self):
        # Gun frame in game space (position, rotation), as characters.js expects.
        p, q, _ = self.root.matrix_world.decompose()
        return {'p': to_list(bgv(p)), 'q': q_list(q_game(q))}

    def show(self, on):
        for o in [self.root] + list(self.root.children_recursive):
            o.hide_render = not on


# ---------------------------------------------------------------- hands
FIST = dict(open=0.0)
KNIFE_HAND = dict(open=0.0, curl=(0.12, 0.18, 0.12), index_curl=(0.0, 0.08, 0.08), thumb=(0.05, 0.0, 0.15, 0.15))
RELAX = dict(open=1.0, curl=(0.3, 0.45, 0.3), thumb_open=0.75, thumb=(0.1, 0.15, 0.1, 0.1))
GUARD = dict(open=1.0, curl=(0.35, 0.55, 0.35), thumb_open=0.7, thumb=(0.15, 0.2, 0.15, 0.15))
LOOSE_FIST = dict(open=0.35, curl=(0.35, 0.55, 0.4), thumb_open=0.3, thumb=(0.1, 0.2, 0.1, 0.1))

# ---------------------------------------------------------------- knife keys
K_R = dict(hand=KNIFE_HAND)
K_L_GUARD = dict(wrist=(0.17, 1.12, 0.26), along=(-0.3, 0.1, 0.95), palm=(-0.5, -0.5, 0.2), pole=(0.65, -0.6, -0.1), hand=GUARD)
KNIFE = {
    'ready': dict(spine=(-6, 8, 0), head=(4, 6, 0),
                  R=dict(K_R, wrist=(-0.17, 1.08, 0.28), along=(0.05, 0.55, 0.83), palm=(1, 0.05, 0), pole=(-0.7, -0.5, -0.3)),
                  L=K_L_GUARD),
    # Running: fists pulled in at the hips like a runner's, claw still out front; the game pumps the
    # arms with the stride on top of this.
    'run': dict(spine=(0, 10, 0), head=(0, -6, 0),
                R=dict(K_R, wrist=(-0.27, 1.1, 0.14), along=(0.0, 0.45, 0.89), palm=(1, 0, 0), pole=(-0.3, -0.6, -0.75)),
                L=dict(wrist=(0.24, 1.1, 0.14), along=(0.0, 0.45, 0.89), palm=(-1, 0, 0), pole=(0.3, -0.6, -0.75), hand=LOOSE_FIST)),
    'cock': dict(spine=(-20, 4, 0), head=(14, 2, 0),
                 R=dict(K_R, wrist=(-0.33, 1.3, 0.05), along=(0.15, 0.35, 0.92), palm=(0.9, -0.3, -0.2), pole=(-0.7, -0.2, -0.6)),
                 L=dict(K_L_GUARD, wrist=(0.13, 1.12, 0.3))),
    'thrust': dict(spine=(18, 12, 0), head=(-8, 6, 0),
                   R=dict(K_R, wrist=(-0.05, 1.18, 0.43), along=(0.35, -0.1, 0.93), palm=(0.75, -0.6, -0.1), pole=(-0.7, -0.6, 0.0)),
                   L=dict(K_L_GUARD, wrist=(0.2, 1.05, 0.12))),
    'inspectA': dict(spine=(0, 4, 0), head=(0, 14, 0),
                     R=dict(K_R, wrist=(-0.12, 1.36, 0.3), along=(0.3, 0.55, 0.78), palm=(0.9, -0.2, -0.3), pole=(-0.6, -0.7, 0.0)),
                     L=K_L_GUARD),
    'inspectB': dict(spine=(0, 4, 0), head=(0, 14, 0),
                     R=dict(K_R, wrist=(-0.12, 1.36, 0.3), along=(0.3, 0.55, 0.78), palm=(-0.25, 0.75, -0.6), pole=(-0.6, -0.7, 0.0)),
                     L=K_L_GUARD),
    'proneReady': dict(prone=True, spine=(-6, -8, 0), head=(4, -6, 0),
                       R=dict(K_R, wrist=(-0.2, 0.25, 1.4), along=(0.15, 0.25, 0.96), palm=(0.95, -0.25, 0.0), pole=(-0.6, -0.8, -0.2)),
                       L=dict(wrist=(0.18, 0.07, 1.38), along=(-0.25, -0.05, 0.97), palm=(0, -1, 0), pole=(0.7, -0.6, -0.3), hand=RELAX)),
    'proneThrust': dict(prone=True, spine=(8, -10, 0), head=(-4, -8, 0),
                        R=dict(K_R, wrist=(-0.13, 0.24, 1.5), along=(0.25, 0.0, 0.97), palm=(0.85, -0.5, 0.0), pole=(-0.6, -0.8, -0.2)),
                        L=dict(wrist=(0.18, 0.07, 1.34), along=(-0.25, -0.05, 0.97), palm=(0, -1, 0), pole=(0.7, -0.6, -0.3), hand=RELAX)),
}
# ---------------------------------------------------------------- emotes
# Each emote has a standing and a prone version: named poses and a track of (seconds, pose) keys
# over the emote's 2.4 s. The game eases into the first key and back out after the last.
FLAT = dict(open=1.0, curl=(-0.06, -0.12, -0.06), spread=-0.02, thumb_open=0.85, thumb=(0.0, -0.25, 0.0, 0.0))
OPEN = dict(open=1.0, curl=(0.06, 0.1, 0.06), spread=0.05, thumb_open=0.9)
POINT = dict(open=0.0, index_open=1.0, index_curl=(-0.05, -0.05, 0.0), curl=(0.1, 0.12, 0.08), thumb_open=0.35)
HIP = dict(open=1.0, curl=(0.15, 0.2, 0.1), thumb_open=0.9)

SIDE_L = dict(wrist=(0.25, 0.97, 0.03), along=(0.1, -1, 0.1), palm=(-1, 0, 0.1), pole=(0.3, 0, -1), hand=RELAX)
SIDE_R = dict(wrist=(-0.29, 0.97, 0.03), along=(-0.1, -1, 0.1), palm=(1, 0, 0.1), pole=(-0.3, 0, -1), hand=RELAX)
PROP_L = dict(wrist=(0.14, 0.06, 1.32), along=(-0.2, -0.05, 0.98), palm=(0, -1, 0), pole=(0.5, -1, -0.3), hand=RELAX)
PROP_R = dict(wrist=(-0.18, 0.06, 1.32), along=(0.2, -0.05, 0.98), palm=(0, -1, 0), pole=(-0.5, -1, -0.3), hand=RELAX)


def wave_arm(x, tilt, y=1.72, z=0.12):
    return dict(wrist=(x, y, z), along=(tilt, 1, 0.1), palm=(0, 0, 1), pole=(-1, -0.6, 0), hand=OPEN)


def pwave_arm(x, tilt):
    return dict(wrist=(x, 0.6, 1.38), along=(tilt, 1, 0.2), palm=(0, -0.15, 1), pole=(-1, -0.6, -0.2), hand=OPEN)


def disco(up, prone=False):
    if up:
        return dict(wrist=(-0.4, 1.76, 0.12), along=(-0.45, 0.85, 0.2), palm=(0.55, 0.4, 0.7), pole=(-1, -0.4, -0.3), hand=POINT)
    return dict(wrist=(-0.04, 1.1, 0.24), along=(0.45, -0.75, 0.4), palm=(-0.6, -0.3, 0.75), pole=(-1, 0.2, 0.2), hand=POINT)


def kick(l, r, head_yaw, roll):
    return dict(prone=True, spine=(0, -14, roll), head=(head_yaw, -10, -roll * 0.8), kneeL=l, kneeR=r, R=PROP_R, L=PROP_L)


EMOTES = {
    'salute': dict(
        stand=dict(poses={
            'A': dict(spine=(0, -3, 0), head=(0, -5, 0),
                      R=dict(tip=(-0.085, 1.665, 0.105), along=(0.93, 0.35, 0.08), palm=(0.05, -0.98, 0.05), pole=(-1, -0.1, 0.15), hand=FLAT),
                      L=dict(SIDE_L, hand=FLAT)),
        }, track=[(0, 'A'), (2.4, 'A')]),
        prone=dict(poses={
            'A': dict(prone=True, spine=(0, -14, 0), head=(0, -8, 0),
                      R=dict(tip=(-0.085, 0.47, 1.37), along=(0.93, 0.35, 0.08), palm=(0.05, -0.98, 0.05), pole=(-1, -0.3, -0.3), hand=FLAT),
                      L=PROP_L),
        }, track=[(0, 'A'), (2.4, 'A')]),
    ),
    'wave': dict(
        stand=dict(poses={
            'C': dict(spine=(0, 0, -4), head=(0, -2, 5), R=wave_arm(-0.36, 0.0), L=SIDE_L),
            'O': dict(spine=(0, 0, -5), head=(0, -2, 5), R=wave_arm(-0.47, -0.35, 1.7), L=SIDE_L),
            'I': dict(spine=(0, 0, -3), head=(0, -2, 5), R=wave_arm(-0.25, 0.35, 1.73), L=SIDE_L),
        }, track=[(0, 'C'), (0.3, 'O'), (0.6, 'I'), (0.9, 'O'), (1.2, 'I'), (1.5, 'O'), (1.8, 'I'), (2.1, 'C'), (2.4, 'C')]),
        prone=dict(poses={
            'C': dict(prone=True, spine=(0, -14, -3), head=(0, -8, 4), R=pwave_arm(-0.27, 0.0), L=PROP_L),
            'O': dict(prone=True, spine=(0, -14, -4), head=(0, -8, 4), R=pwave_arm(-0.37, -0.35), L=PROP_L),
            'I': dict(prone=True, spine=(0, -14, -2), head=(0, -8, 4), R=pwave_arm(-0.17, 0.35), L=PROP_L),
        }, track=[(0, 'C'), (0.3, 'O'), (0.6, 'I'), (0.9, 'O'), (1.2, 'I'), (1.5, 'O'), (1.8, 'I'), (2.1, 'C'), (2.4, 'C')]),
    ),
    'point': dict(
        stand=dict(poses={
            'A': dict(spine=(-6, 4, 0), head=(-6, 2, 0),
                      R=dict(wrist=(-0.24, 1.42, 0.38), along=(-0.08, 0.05, 1), palm=(0.4, -0.9, 0), pole=(-0.6, -0.8, 0), hand=POINT), L=SIDE_L),
            'B': dict(spine=(-4, 2, 0), head=(-6, 2, 0),
                      R=dict(wrist=(-0.24, 1.4, 0.3), along=(-0.08, 0.12, 1), palm=(0.4, -0.9, 0), pole=(-0.6, -0.8, 0), hand=POINT), L=SIDE_L),
        }, track=[(0, 'A'), (0.35, 'B'), (0.6, 'A'), (2.4, 'A')]),
        prone=dict(poses={
            'A': dict(prone=True, spine=(-4, -12, 0), head=(-4, -8, 0),
                      R=dict(wrist=(-0.25, 0.38, 1.5), along=(-0.05, 0.15, 1), palm=(0.4, -0.9, 0), pole=(-0.6, -1, 0), hand=POINT), L=PROP_L),
            'B': dict(prone=True, spine=(-2, -12, 0), head=(-4, -8, 0),
                      R=dict(wrist=(-0.25, 0.4, 1.42), along=(-0.05, 0.25, 1), palm=(0.4, -0.9, 0), pole=(-0.6, -1, 0), hand=POINT), L=PROP_L),
        }, track=[(0, 'A'), (0.35, 'B'), (0.6, 'A'), (2.4, 'A')]),
    ),
    'cheer': dict(
        stand=dict(poses={
            'U': dict(spine=(0, -6, 0), head=(0, -10, 0), clavR=(0, 0, -12), clavL=(0, 0, 12),
                      R=dict(wrist=(-0.36, 1.78, 0.1), along=(-0.3, 1, 0.1), palm=(0, 0, 1), pole=(-1, -0.5, -0.2), hand=OPEN),
                      L=dict(wrist=(0.33, 1.78, 0.1), along=(0.3, 1, 0.1), palm=(0, 0, 1), pole=(1, -0.5, -0.2), hand=OPEN)),
            'D': dict(spine=(0, -3, 0), head=(0, -6, 0), clavR=(0, 0, -6), clavL=(0, 0, 6),
                      R=dict(wrist=(-0.38, 1.64, 0.12), along=(-0.35, 1, 0.15), palm=(0, 0, 1), pole=(-1, -0.6, -0.2), hand=OPEN),
                      L=dict(wrist=(0.35, 1.64, 0.12), along=(0.35, 1, 0.15), palm=(0, 0, 1), pole=(1, -0.6, -0.2), hand=OPEN)),
        }, track=[(0, 'U'), (0.3, 'D'), (0.6, 'U'), (0.9, 'D'), (1.2, 'U'), (1.5, 'D'), (1.8, 'U'), (2.4, 'U')]),
        prone=dict(poses={
            'U': dict(prone=True, spine=(0, -18, 0), head=(0, -12, 0), kneeL=0.5, kneeR=0.5,
                      R=dict(wrist=(-0.37, 0.56, 1.4), along=(-0.35, 0.75, 0.55), palm=(0, -0.6, 0.8), pole=(-1, -0.6, -0.3), hand=OPEN),
                      L=dict(wrist=(0.33, 0.57, 1.39), along=(0.35, 0.75, 0.55), palm=(0, -0.6, 0.8), pole=(1, -0.6, -0.3), hand=OPEN)),
            'D': dict(prone=True, spine=(0, -14, 0), head=(0, -9, 0), kneeL=0.2, kneeR=0.2,
                      R=dict(wrist=(-0.36, 0.46, 1.44), along=(-0.35, 0.6, 0.7), palm=(0, -0.75, 0.65), pole=(-1, -0.6, -0.3), hand=OPEN),
                      L=dict(wrist=(0.32, 0.47, 1.43), along=(0.35, 0.6, 0.7), palm=(0, -0.75, 0.65), pole=(1, -0.6, -0.3), hand=OPEN)),
        }, track=[(0, 'U'), (0.3, 'D'), (0.6, 'U'), (0.9, 'D'), (1.2, 'U'), (1.5, 'D'), (1.8, 'U'), (2.4, 'U')]),
    ),
    'dance': dict(
        stand=dict(poses={
            'U': dict(spine=(8, 0, 6), head=(-10, -4, 4), R=disco(True),
                      L=dict(wrist=(0.22, 1.04, 0.02), along=(-0.25, -0.5, 0.8), palm=(-0.95, 0, 0.1), pole=(1, 0.2, -0.3), hand=HIP)),
            'D': dict(spine=(-6, 4, -6), head=(8, 6, -4), R=disco(False),
                      L=dict(wrist=(0.22, 1.04, 0.02), along=(-0.25, -0.5, 0.8), palm=(-0.95, 0, 0.1), pole=(1, 0.2, -0.3), hand=HIP)),
        }, track=[(0, 'U'), (0.3, 'D'), (0.6, 'U'), (0.9, 'D'), (1.2, 'U'), (1.5, 'D'), (1.8, 'U'), (2.1, 'D'), (2.4, 'U')]),
        prone=dict(poses={
            'L': kick(1.2, 0.1, 12, 5),
            'R': kick(0.1, 1.2, -12, -5),
        }, track=[(0, 'L'), (0.3, 'R'), (0.6, 'L'), (0.9, 'R'), (1.2, 'L'), (1.5, 'R'), (1.8, 'L'), (2.1, 'R'), (2.4, 'L')]),
    ),
}

STAND_VIEWS = [('front', None, None), ('q34', None, None), ('side', None, None), ('back', None, None)]
PRONE_VIEWS = [('pfront', None, None), ('pq34', None, None), ('pside', None, None), ('pback', None, None)]
HAND_VIEWS = [('', '@knife', (-0.5, 0.05, 0.1)), ('', 'R_Hand', (-0.05, 0.08, 0.45)), ('', '@knife', (0.5, 0.05, 0.1))]


UPPER = ['Waist', 'Spine01', 'Spine02', 'NeckTwist01', 'NeckTwist02', 'Head'] + [
    f'{s}_{n}' for s in ('R', 'L') for n in (
        'Clavicle', 'Upperarm', 'UpperarmTwist01', 'UpperarmTwist02', 'Forearm', 'ForearmTwist01', 'ForearmTwist02', 'Hand',
        *(f'{f}{i}' for f in ('Thumb',) + FINGERS for i in (1, 2, 3)))]


def bone_set(body, keys):
    # The upper body, plus any other bone a key turns away from its base stance (standing, or the
    # game's own lying-down pose, which it already applies itself), e.g. the legs of a prone kick.
    names = set(UPPER)
    local = lambda cap, n, par: (cap[par].inverted() @ cap[n]) if par in cap else cap[n]
    for cap, base in keys:
        for n in cap:
            if n in names:
                continue
            pb = body.rig.B[n]
            par = short(pb.parent.name) if pb.parent else None
            a = (local(base, n, par).inverted() @ local(cap, n, par)).angle
            if min(a, 2 * math.pi - a) > 2e-4:
                names.add(n)
    return names


def capture(body):
    return {n: body.export(n) for n in body.rig.B}


def check(body):
    return {n: to_list(body.model_pos(n), 4) for n in ('R_Hand', 'L_Hand', 'Head')}


def pack(cap, names):
    return [[round(c, 5) for c in q_list(cap[n])] for n in names]


def author_emote(sc, cam, body, name, em):
    out = {}
    for variant in ('stand', 'prone'):
        v = em[variant]
        caps, rows = {}, []
        for pn, spec in v['poses'].items():
            info = pose(body, spec)
            caps[pn] = (capture(body), check(body), body.base)
            miss = {s: round(i['reach'], 3) for s, i in info.items() if i['reach'] > 0.005}
            print(f'{name} {variant} {pn}', f'out of reach: {miss}' if miss else '')
            if RENDER:
                rows.append(shoot(sc, cam, None, PRONE_VIEWS if spec.get('prone') else STAND_VIEWS, body, 300, 340))
        if RENDER:
            save_sheet(rows, os.path.join(PREV, f'{name}-{variant}.png'))
        names = sorted(bone_set(body, [(c, b) for c, _, b in caps.values()]))
        print(f'{name} {variant}: {len(names)} bones', sorted(set(names) - set(UPPER)))
        out[variant] = {
            'bones': names,
            'poses': {pn: pack(c, names) for pn, (c, _, _) in caps.items()},
            'check': {pn: ck for pn, (_, ck, _) in caps.items()},
            'track': [[t, pn] for t, pn in v['track']],
        }
    return out


REVIEW = next((a.split('=', 1)[1] for a in ARGS if a.startswith('--review=')), None)
UPPER_VIEWS = [('', 'Spine02', (0.25, 0.05, 1.5)), ('', 'Spine02', (-1.0, 0.1, 1.1)), ('', 'Spine02', (-1.5, 0.0, 0.2))]
PRONE_UPPER = [('', 'Head', (0.2, 0.25, 1.4)), ('', 'Head', (-1.0, 0.35, 0.9)), ('', 'Head', (-1.4, 0.15, -0.2))]


def review(sc, cam, body, name, spec, extra=()):
    # Larger stills of one key: upper body from the front, three-quarter and side, then close-ups.
    views = (PRONE_UPPER if spec.get('prone') else UPPER_VIEWS) + list(extra)
    tiles = []
    for v in views:
        tiles += shoot(sc, cam, None, [v], body, 420, 480)
    save_sheet([tiles[:3], tiles[3:6]] if len(tiles) > 3 else [tiles], os.path.join(PREV, f'review-{name}.png'))


def author_knife(sc, cam, body, knife):
    keys, rows = {}, []
    pose(body, KNIFE['ready'])
    knife.grip(body)
    frame = knife.frame()
    if REVIEW in KNIFE:
        pose(body, KNIFE[REVIEW])
        knife.follow(body)
        review(sc, cam, body, REVIEW, KNIFE[REVIEW], HAND_VIEWS)
        return None
    for name, spec in KNIFE.items():
        info = pose(body, spec)
        knife.follow(body)
        keys[name] = (capture(body), check(body), body.base)
        miss = {s: round(i['reach'], 3) for s, i in info.items() if i['reach'] > 0.005}
        print('knife', name, f'out of reach: {miss}' if miss else '')
        if RENDER:
            views = (PRONE_VIEWS if spec.get('prone') else STAND_VIEWS) + HAND_VIEWS
            rows.append(shoot(sc, cam, None, views, body, 260, 320))
    if RENDER:
        save_sheet(rows, os.path.join(PREV, 'knife.png'))
    names = sorted(bone_set(body, [(d, b) for d, _, b in keys.values()]))
    print(f'knife: {len(names)} bones', sorted(set(names) - set(UPPER)))
    return {
        'bones': names,
        'gun': frame,
        'poses': {k: pack(d, names) for k, (d, _, _) in keys.items()},
        'check': {k: c for k, (_, c, _) in keys.items()},
    }


# ---------------------------------------------------------------- probe
def probe(sc, cam, body):
    rig = body.stand()
    print('floor', round(body.floor, 4), 'sole', round(body.sole, 4))
    for n in ('Hip', 'Spine02', 'Head', 'R_Eye', 'L_Eye', 'R_Clavicle', 'R_Upperarm', 'R_Forearm', 'R_Hand', 'L_Upperarm', 'L_Hand'):
        print('stand', n, to_list(bgv(rig.wpos(n)), 3))
    shape_hand(body, 'R', dict(open=1.0))
    shape_hand(body, 'L', dict(open=0.0))
    shoot(sc, cam, 'probe-open', [('rhand_open', 'R_Hand', (-0.35, 0.05, 0.3)), ('front', None, None)], body)
    rig = body.lie()
    for n in ('Hip', 'Spine02', 'Head', 'R_Eye', 'R_Upperarm', 'R_Forearm', 'R_Hand', 'L_Upperarm', 'L_Hand', 'L_Foot'):
        print('prone', n, to_list(bgv(rig.wpos(n)), 3))
    shoot(sc, cam, 'probe-prone', [('pside', None, None), ('pq34', None, None)], body)


# ---------------------------------------------------------------- rendering
VIEWS = {
    'front': ((0.15, 1.45, 2.6), (0.0, 1.15, 0.1), 36),
    'q34': ((-1.7, 1.6, 1.9), (-0.05, 1.15, 0.15), 36),
    'side': ((-2.6, 1.35, 0.3), (0.0, 1.15, 0.2), 36),
    'back': ((-0.5, 1.7, -2.4), (-0.05, 1.2, 0.2), 36),
    'pfront': ((0.2, 0.9, 3.6), (-0.05, 0.3, 1.2), 32),
    'pside': ((-2.8, 0.8, 1.1), (0.0, 0.3, 0.95), 36),
    'pq34': ((-1.7, 1.35, 2.9), (-0.05, 0.3, 1.15), 34),
    'pback': ((-0.6, 1.5, -1.4), (-0.05, 0.3, 1.0), 36),
}


def ground():
    if 'Ground' in bpy.data.objects:
        return
    bpy.ops.mesh.primitive_plane_add(size=12, location=(0, 0, 0))
    g = bpy.context.active_object
    g.name = 'Ground'
    m = bpy.data.materials.new('GroundMat')
    m.use_nodes = True
    bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs['Base Color'].default_value = (0.42, 0.39, 0.33, 1)
    bsdf.inputs['Roughness'].default_value = 1
    g.data.materials.append(m)


def shoot(sc, cam, name, views, body, w=300, h=360):
    """views: list of (view name, bone or None, offset). With a bone, the camera sits at bone + offset
    (game axes) looking at the bone. Returns the rendered tiles as numpy arrays."""
    ground()
    bpy.data.objects['Ground'].location = (0, 0, 0 if body.prone else body.floor)
    sc.render.resolution_x, sc.render.resolution_y = w, h
    tiles = []
    for vname, bone, off in views:
        if bone == '@knife':
            # Side-on to the blade: off = (along the knife's flat normal, up, toward the claw), metres.
            m = bpy.data.objects['gunroot_karambit'].matrix_world
            c = m.translation
            ax = [(m.to_3x3() @ (C3 @ Vector(v))).normalized() for v in ((1, 0, 0), (0, 1, 0), (0, 0, -1))]
            tgt = bgv(c)
            pos, fov = bgv(c + ax[0] * off[0] + ax[1] * off[1] + ax[2] * off[2]), 26
        elif bone:
            tgt = bgv(body.rig.wpos(bone))
            pos, fov = tgt + Vector(off), 26 if Vector(off).length < 0.8 else 34
        else:
            pos, tgt, fov = VIEWS[vname]
            pos, tgt = Vector(pos), Vector(tgt)
        cam.data.angle = math.radians(fov)
        cam.location = gb(pos)
        cam.rotation_euler = (gb(tgt) - cam.location).to_track_quat('-Z', 'Y').to_euler()
        path = os.path.join(tempfile.gettempdir(), 'gesture-tile.png')
        sc.render.filepath = path
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(path, check_existing=False)
        px = np.array(img.pixels[:], dtype=np.float32).reshape(img.size[1], img.size[0], 4)
        bpy.data.images.remove(img)
        tiles.append(px)
    if name:
        save_sheet([tiles], os.path.join(PREV, name + '.png'))
    return tiles


def save_sheet(rows, path):
    h = max(t.shape[0] for r in rows for t in r)
    w = max(sum(t.shape[1] for t in r) for r in rows)
    sheet = np.ones((h * len(rows), w, 4), dtype=np.float32)
    # Blender image pixels start at the bottom row; stack rows so the first one ends up on top.
    for ri, r in enumerate(rows):
        x = 0
        y0 = (len(rows) - 1 - ri) * h
        for t in r:
            sheet[y0:y0 + t.shape[0], x:x + t.shape[1]] = t
            x += t.shape[1]
    img = bpy.data.images.new('sheet', width=w, height=h * len(rows), alpha=True)
    img.pixels = sheet.ravel()
    img.filepath_raw = path
    img.file_format = 'PNG'
    img.save()
    bpy.data.images.remove(img)


def main():
    os.makedirs(PREV, exist_ok=True)
    sc, cam = setup()
    try:
        sc.eevee.taa_render_samples = 8
    except AttributeError:
        pass
    arm = load_operator()
    body = Body(arm)
    if PROBE:
        probe(sc, cam, body)
        return
    data = {}
    if os.path.isfile(OUT_JS):
        txt = open(OUT_JS, encoding='utf-8').read()
        data = json.loads(txt[txt.index('{'):txt.rindex('}') + 1])
    knife = Knife()
    knife.show(False)
    if (not ONLY or 'knife' in ONLY) and (not REVIEW or REVIEW in KNIFE):
        knife.show(True)
        out = author_knife(sc, cam, body, knife)
        knife.show(False)
        if out is None:
            return
        data['knife'] = out
    if REVIEW and '.' in REVIEW:
        em, variant, pn = REVIEW.split('.')
        spec = EMOTES[em][variant]['poses'][pn]
        pose(body, spec)
        review(sc, cam, body, REVIEW, spec, [('', 'R_Hand', (-0.3, 0.1, 0.35)), ('', 'R_Hand', (0.1, 0.05, 0.45)), ('', 'L_Hand', (0.3, 0.1, 0.35))])
        return
    emotes = data.setdefault('emotes', {})
    for name, em in EMOTES.items():
        if not ONLY or name in ONLY:
            emotes[name] = author_emote(sc, cam, body, name, em)
    with open(OUT_JS, 'w', encoding='utf-8') as f:
        f.write('// Generated by tools/author-gestures.py (Blender). Per key: world-space bone rotations away from\n')
        f.write('// the operator file pose, in game root space. Do not edit by hand.\n')
        f.write('export const GESTURES = ')
        json.dump(data, f, separators=(',', ':'))
        f.write(';\n')
    print('WROTE', OUT_JS, sorted(data))


main()
