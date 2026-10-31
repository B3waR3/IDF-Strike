# Shared Blender helpers for posing the operator rig (tools/author-holds.py, tools/author-gestures.py).
# Poses are set as world-space rotations on the pose bones; exports are each bone's world-space turn
# away from the operator's file pose, converted to game space (+Y up, character faces +Z, right is -X).
import bpy
import json
import math
import os
import re
import struct
from mathutils import Vector, Matrix, Quaternion

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
MODELS = os.path.join(ROOT, 'assets', 'models')

C3 = Matrix(((1, 0, 0), (0, 0, -1), (0, 1, 0)))  # game -> blender
CI = C3.transposed()


def gb(v):
    return C3 @ Vector(v)


def bgv(v):
    return CI @ Vector(v)


def q_game(q):
    return (CI @ q.to_matrix() @ C3).to_quaternion()


def q_blend(q):
    return (C3 @ q.to_matrix() @ CI).to_quaternion()


def rot_g(axis, deg):
    # Rotation about a game-space axis, as a Blender world rotation.
    return q_blend(Quaternion(Vector(axis).normalized(), math.radians(deg)))


def short(n):
    return re.sub(r'_\d+$', '', n.replace('CC_Base_', ''))


# ---------------------------------------------------------------- scene
def setup():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = 'BLENDER_EEVEE'
    sc.render.resolution_x, sc.render.resolution_y = 640, 800
    try:
        sc.eevee.taa_render_samples = 24
    except AttributeError:
        pass
    w = bpy.data.worlds.new('W')
    sc.world = w
    w.use_nodes = True
    bg = next(n for n in w.node_tree.nodes if n.type == 'BACKGROUND')
    bg.inputs[0].default_value = (0.52, 0.57, 0.63, 1)
    bg.inputs[1].default_value = 0.9
    sun = bpy.data.objects.new('Sun', bpy.data.lights.new('Sun', 'SUN'))
    sc.collection.objects.link(sun)
    sun.data.energy = 3.2
    sun.rotation_euler = (0.75, 0.25, -0.6)
    fill = bpy.data.objects.new('Fill', bpy.data.lights.new('Fill', 'AREA'))
    sc.collection.objects.link(fill)
    fill.data.energy = 180
    fill.data.size = 3
    fill.location = gb((0.8, 1.8, 2.0))
    fill.rotation_euler = (gb((0, 1.2, 0)) - fill.location).to_track_quat('-Z', 'Y').to_euler()
    cam = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam'))
    sc.collection.objects.link(cam)
    sc.camera = cam
    return sc, cam


def load_operator():
    bpy.ops.import_scene.gltf(filepath=os.path.join(MODELS, 'operator.glb'))
    arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
    if arm.animation_data:
        arm.animation_data.action = None
    for pb in arm.pose.bones:
        pb.rotation_mode = 'QUATERNION'
    bpy.context.view_layer.update()
    return arm


def mesh_points(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    pts = []
    for o in objs:
        if o.type != 'MESH':
            continue
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        mw = o.matrix_world
        pts.extend(mw @ v.co for v in me.vertices)
        ev.to_mesh_clear()
    return pts


def load_gun(cfg):
    # Same normalisation as src/models.js (gun frame: metres, muzzle -Z, +Y up, bbox centre at origin).
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=os.path.join(MODELS, cfg['file'] + '.glb'))
    added = [o for o in bpy.data.objects if o not in before]
    groot = bpy.data.objects.new('gunroot_' + cfg['file'], None)
    inner = bpy.data.objects.new('inner_' + cfg['file'], None)
    for o in (groot, inner):
        bpy.context.scene.collection.objects.link(o)
    inner.parent = groot
    for o in added:
        if o.parent is None:
            o.parent = inner
    inner.rotation_mode = 'XYZ'
    inner.rotation_euler = (0, 0, cfg['rotY'])
    bpy.context.view_layer.update()
    pts = mesh_points(added)
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    size = mx - mn
    s = cfg.get('scale') or cfg['len'] / size.y
    inner.scale = (s, s, s)
    inner.location = -(mn + mx) * 0.5 * s
    for o in added:
        if o.name in cfg.get('hide', []):
            o.hide_render = True
    bpy.context.view_layer.update()
    # Gun-frame size (game axes): x = blender x, y = blender z, z = blender y.
    return groot, added, Vector((size.x, size.z, size.y)) * s


def remove_objects(objs):
    for o in objs:
        try:
            bpy.data.objects.remove(o, do_unlink=True)
        except ReferenceError:
            pass


# ---------------------------------------------------------------- bone helpers
class Rig:
    def __init__(self, arm):
        self.arm = arm
        self.B = {short(pb.name): pb for pb in arm.pose.bones}
        _, self.aw_rot, _ = arm.matrix_world.decompose()
        self.basis = {n: (pb.location.copy(), pb.rotation_quaternion.copy(), pb.scale.copy()) for n, pb in self.B.items()}
        self.def_rot = {n: self.wrot(n) for n in self.B}
        self.def_pos = {n: self.wpos(n) for n in self.B}

    def wrot(self, n):
        return (self.aw_rot @ self.B[n].matrix.decompose()[1]).normalized()

    def wpos(self, n):
        return self.arm.matrix_world @ self.B[n].head

    def set_wrot(self, n, q):
        pb = self.B[n]
        loc, _, sca = pb.matrix.decompose()
        pb.matrix = Matrix.LocRotScale(loc, (self.aw_rot.inverted() @ q).normalized(), sca)
        bpy.context.view_layer.update()

    def turn(self, n, q):
        self.set_wrot(n, q @ self.wrot(n))

    def reset(self):
        for n, pb in self.B.items():
            loc, q, s = self.basis[n]
            pb.location, pb.rotation_quaternion, pb.scale = loc, q, s
        bpy.context.view_layer.update()

    def delta(self, n):
        return (self.wrot(n) @ self.def_rot[n].inverted()).normalized()


def twist_angle(q, axis):
    p = q.x * axis.x + q.y * axis.y + q.z * axis.z
    a = 2 * math.atan2(p, q.w)
    return (a + math.pi) % (2 * math.pi) - math.pi


def basis_q(along, palm):
    x = along.normalized()
    z = x.cross(palm).normalized()
    y = z.cross(x)
    return Matrix((x, y, z)).transposed().to_quaternion()


def hand_frame(rig, side):
    d = rig.def_pos
    along = (d[f'{side}_Mid1'] - d[f'{side}_Hand']).normalized()
    across = (d[f'{side}_Pinky1'] - d[f'{side}_Index1']).normalized()
    palm = along.cross(across) * (1 if side == 'R' else -1)
    palm = (palm - along * palm.dot(along)).normalized()
    return along, palm


def fist_channel(rig, side):
    # The tube the file-pose fist closes around: per finger, halfway between the palm (along the
    # metacarpal) and the curled middle phalanx. Returns centre, axis (index -> little finger) and
    # the direction from the palm into the channel, all in the file pose (Blender world).
    d = rig.def_pos
    w = d[f'{side}_Hand']
    chans, palms = [], []
    for f in ('Index', 'Mid', 'Ring', 'Pinky'):
        palm_pt = w + (d[f'{side}_{f}1'] - w) * 0.6
        finger_pt = (d[f'{side}_{f}2'] + d[f'{side}_{f}3']) * 0.5
        chans.append((palm_pt + finger_pt) * 0.5)
        palms.append(palm_pt)
    c = sum(chans, Vector()) / 4
    axis = (chans[3] - chans[0]).normalized()
    into = c - sum(palms, Vector()) / 4
    into = (into - axis * into.dot(axis)).normalized()
    return c, axis, into


def solve_arm(rig, side, wrist, hand_q, pole, k_upper=(0.7, 0.35), k_fore=(0.3, 0.7)):
    S = side
    up, fo, hd = f'{S}_Upperarm', f'{S}_Forearm', f'{S}_Hand'
    sp = rig.wpos(up)
    e0, w0 = rig.wpos(fo), rig.wpos(hd)
    la, lb = (e0 - sp).length, (w0 - e0).length
    d = rig.def_pos
    u_def = (d[fo] - d[up]).normalized()
    f_def = (d[hd] - d[fo]).normalized()
    h_local = rig.def_rot[up].inverted() @ u_def.cross(f_def).normalized()

    t = wrist - sp
    dist = min(t.length, (la + lb) * 0.9995)
    dv = t.normalized()
    cos_a = (la * la + dist * dist - lb * lb) / (2 * la * dist)
    a = math.acos(max(-1, min(1, cos_a)))
    pv = pole - dv * pole.dot(dv)
    pv.normalize()
    elbow = sp + dv * (math.cos(a) * la) + pv * (math.sin(a) * la)
    w_t = sp + dv * dist
    u_new = (elbow - sp).normalized()
    f_new = (w_t - elbow).normalized()
    n_new = u_new.cross(f_new).normalized()

    r_cur = rig.wrot(up)
    q_sw = (e0 - sp).normalized().rotation_difference(u_new)
    r1 = q_sw @ r_cur
    h1 = r1 @ h_local
    h1 = (h1 - u_new * h1.dot(u_new)).normalized()
    roll = math.atan2(h1.cross(n_new).dot(u_new), h1.dot(n_new))
    r_up = Quaternion(u_new, roll) @ r1
    rig.set_wrot(up, r_up)

    e_now = rig.wpos(fo)
    rig.turn(fo, (rig.wpos(hd) - e_now).normalized().rotation_difference((w_t - e_now).normalized()))
    r_fo = rig.wrot(fo)
    rig.set_wrot(hd, hand_q)

    # Pronation: the hand's roll about the forearm, shared out along the forearm twist bones.
    follow = r_fo @ rig.def_rot[fo].inverted() @ rig.def_rot[hd]
    phi = twist_angle(hand_q @ follow.inverted(), f_new)
    for n, k in ((f'{S}_ForearmTwist01', k_fore[0]), (f'{S}_ForearmTwist02', k_fore[1])):
        rig.set_wrot(n, Quaternion(f_new, k * phi) @ r_fo @ rig.def_rot[fo].inverted() @ rig.def_rot[n])
    # Upper arm roll relative to a pure swing from the file pose; the twist bones undo part of it.
    swing = u_def.rotation_difference(u_new) @ rig.def_rot[up]
    theta = twist_angle(r_up @ swing.inverted(), u_new)
    for n, k in ((f'{S}_UpperarmTwist01', k_upper[0]), (f'{S}_UpperarmTwist02', k_upper[1])):
        rig.set_wrot(n, Quaternion(u_new, -k * theta) @ r_up @ rig.def_rot[up].inverted() @ rig.def_rot[n])
    return dict(reach=(wrist - w_t).length, elbow=elbow, pron=math.degrees(phi), roll=math.degrees(theta))


def curl_hand(rig, side, curls, thumb):
    along, palm = hand_frame(rig, side)
    hd = f'{side}_Hand'
    dq = rig.delta(hd)
    axis = dq @ along.cross(palm).normalized()
    for f, angs in curls.items():
        for i, ang in enumerate(angs, 1):
            n = f'{side}_{f}{i}'
            if n in rig.B and ang:
                rig.turn(n, Quaternion(axis, ang))
    # Thumb: joint 1 flexes about its own axis and swings across the palm; 2-3 flex.
    t1, t2, t3 = (f'{side}_Thumb{i}' for i in (1, 2, 3))
    tdir = (rig.wpos(t2) - rig.wpos(t1)).normalized()
    palm_w = dq @ palm
    t_axis = tdir.cross(palm_w).normalized()
    flex1, opp, flex2, flex3 = thumb
    if opp:
        rig.turn(t1, Quaternion(palm_w, opp * (1 if side == 'R' else -1)))
    if flex1:
        rig.turn(t1, Quaternion(t_axis, flex1))
    for n, ang, nxt in ((t2, flex2, t3), (t3, flex3, None)):
        if not ang:
            continue
        rig.turn(n, Quaternion(t_axis, ang))


def to_list(v, n=5):
    return [round(float(c), n) for c in v]


def q_list(q):
    q = q.normalized()
    return [round(q.x, 6), round(q.y, 6), round(q.z, 6), round(q.w, 6)]


def add_marker(name, pos, color):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.008, location=pos)
    o = bpy.context.active_object
    o.name = name
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs['Base Color'].default_value = color
    bsdf.inputs['Emission Color'].default_value = color
    bsdf.inputs['Emission Strength'].default_value = 3
    o.data.materials.append(m)
    return o


# ---------------------------------------------------------------- glTF file pose
def gltf_rotations(name='operator'):
    # Per bone (short name): the glTF node's local rotation and its parent's world rotation in the
    # file pose, in game space (the glTF scene frame). Local identity is the CC T-pose: open fingers.
    with open(os.path.join(MODELS, name + '.glb'), 'rb') as f:
        data = f.read()
    n = struct.unpack('<I', data[12:16])[0]
    nodes = json.loads(data[20:20 + n])['nodes']
    parent = {c: i for i, nd in enumerate(nodes) for c in nd.get('children', [])}
    local = [Quaternion((r[3], r[0], r[1], r[2])) for r in (nd.get('rotation', [0, 0, 0, 1]) for nd in nodes)]
    world = {}

    def w(i):
        if i not in world:
            world[i] = (w(parent[i]) @ local[i]) if i in parent else local[i]
        return world[i]

    out = {}
    for i, nd in enumerate(nodes):
        if nd.get('name', '').startswith('CC_Base_'):
            out[short(nd['name'])] = (local[i], w(parent[i]) if i in parent else Quaternion())
    return out
