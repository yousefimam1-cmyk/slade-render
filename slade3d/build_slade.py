"""Slade 3D VTuber build script (Blender 4.x/5.x, bpy, headless).

Run:  python3 build_slade.py [--render] [--fast]
  builds slade.blend next to this file. --render also writes the hero + sheet PNGs.
Everything is procedural: re-running rebuilds from an empty scene.
"""
import bpy, bmesh, math, json, os, sys, time
from mathutils import Vector, Matrix, Euler
from mathutils.bvhtree import BVHTree

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_BLEND = os.path.join(HERE, "slade.blend")
DOCS = "/home/claude/docs_out"
ARGS = sys.argv[1:]

# ----------------------------------------------------------------- utils
def srgb(h):
    h = h.lstrip('#')
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [(v / 12.92) if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return (*lin, 1.0)

def smooth(t):
    t = max(0.0, min(1.0, t)); return t * t * (3 - 2 * t)

def lerp(a, b, t): return a + (b - a) * t

def clear_scene():
    for coll in (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.curves,
                 bpy.data.armatures, bpy.data.lights, bpy.data.cameras, bpy.data.node_groups,
                 bpy.data.images, bpy.data.actions):
        for b in list(coll):
            coll.remove(b)

def link(obj):
    bpy.context.scene.collection.objects.link(obj); return obj

def mesh_obj(name, verts, faces, mats=(), smooth_shade=True, mat_idx=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], faces)
    me.validate(clean_customdata=False)
    me.update()
    ob = link(bpy.data.objects.new(name, me))
    for m in mats: me.materials.append(m)
    if mat_idx is not None:
        me.polygons.foreach_set('material_index', mat_idx[:len(me.polygons)])
    me.polygons.foreach_set('use_smooth', [smooth_shade] * len(me.polygons))
    return ob

def apply_mods(ob):
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = bpy.data.meshes.new_from_object(ev)
    old = ob.data; ob.modifiers.clear(); ob.data = me
    bpy.data.meshes.remove(old)

def set_smooth(ob, v=True):
    ob.data.polygons.foreach_set('use_smooth', [v] * len(ob.data.polygons))

# --------------------------------------------------------------- head shape
# Character faces -Y, Z up, +X = character's LEFT (Blender .L convention).
def head_deform(p):
    x, y, z = p
    # v3: leaner, sharper helmet (narrower, slightly taller, flatter sides, pointed jaw guard)
    x *= 0.86; y *= 0.96; z *= 1.05
    if z > 0:
        x *= 1 - 0.05 * (z / 1.05) ** 2                  # tapered crown, less bubble
    if z < 0:
        t = min(1.0, -z / 1.05)
        front = max(0.0, -y / 0.96)
        x *= 1 - 0.30 * t ** 1.5 - 0.30 * (t ** 2.2) * front
        y *= 1 - 0.10 * t ** 2
        z -= 0.21 * (t ** 2) * (front ** 1.5)          # V chin pulled down at the front
    return Vector((x, y, z))

def sph(az, el):
    az, el = math.radians(az), math.radians(el)
    return Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))

def head_surf(az, el, off=0.0, scale=1.0):
    d = sph(az, el)
    p = head_deform(d) * scale
    e = 0.15
    a = head_deform(sph(az + e, el)) * scale; b = head_deform(sph(az - e, el)) * scale
    c = head_deform(sph(az, el + e)) * scale; dd = head_deform(sph(az, el - e)) * scale
    n = (a - b).cross(c - dd)
    if n.length < 1e-9: n = p.normalized()
    n.normalize()
    if n.dot(p) < 0: n = -n
    return p + n * off, n

def sphere_grid(name, scale=1.0, nu=96, nv=72, mats=()):
    # poles along X (hidden under the ear cups)
    verts, faces = [], []
    for j in range(1, nv):
        a = math.pi * j / nv
        for i in range(nu):
            b = 2 * math.pi * i / nu
            p = Vector((math.cos(a), math.sin(a) * math.cos(b), math.sin(a) * math.sin(b)))
            verts.append(head_deform(p) * scale)
    verts.append(head_deform(Vector((1, 0, 0))) * scale)
    verts.append(head_deform(Vector((-1, 0, 0))) * scale)
    ip, im = len(verts) - 2, len(verts) - 1
    for j in range(nv - 2):
        for i in range(nu):
            a = j * nu + i; b = j * nu + (i + 1) % nu
            faces.append((a, b, b + nu, a + nu))
    for i in range(nu):
        faces.append((ip, (i + 1) % nu, i))
        o = (nv - 2) * nu
        faces.append((im, o + i, o + (i + 1) % nu))
    ob = mesh_obj(name, verts, faces, mats)
    # fix normals outward
    bm = bmesh.new(); bm.from_mesh(ob.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(ob.data); bm.free()
    return ob

# ------------------------------------------------------------ sweep / lathe
def catmull(pts, n_per, closed=False):
    out = []
    P = list(pts); N = len(P)
    rng = range(N) if closed else range(N - 1)
    for i in rng:
        p0 = P[(i - 1) % N] if closed else P[max(i - 1, 0)]
        p1 = P[i]; p2 = P[(i + 1) % N]
        p3 = P[(i + 2) % N] if closed else P[min(i + 2, N - 1)]
        for k in range(n_per):
            t = k / n_per
            t2, t3 = t * t, t * t * t
            out.append(0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3))
    if not closed: out.append(P[-1].copy())
    return out

def sweep(name, path, profile, closed=False, ups=None, scales=None, mats=(), cap=True):
    """profile: list of (u,v) 2D points (closed loop). ups: per-point up vector."""
    verts, faces = [], []
    n = len(path); m = len(profile)
    for i, p in enumerate(path):
        if closed:
            t = (path[(i + 1) % n] - path[i - 1])
        else:
            t = path[min(i + 1, n - 1)] - path[max(i - 1, 0)]
        t.normalize()
        up = ups[i] if ups else Vector((0, 0, 1))
        if abs(up.dot(t)) > 0.95: up = Vector((0, 1, 0)) if abs(t.y) < 0.9 else Vector((1, 0, 0))
        side = t.cross(up).normalized(); up2 = side.cross(t).normalized()
        s = scales[i] if scales else (1.0, 1.0)
        for (u, v) in profile:
            verts.append(p + side * u * s[0] + up2 * v * s[1])
    rings = n if closed else n - 1
    for i in range(rings):
        a = i * m; b = ((i + 1) % n) * m
        for k in range(m):
            faces.append((a + k, a + (k + 1) % m, b + (k + 1) % m, b + k))
    if not closed and cap:
        c0 = len(verts); verts.append(sum((verts[k] for k in range(m)), Vector()) / m)
        c1 = len(verts); verts.append(sum((verts[(n - 1) * m + k] for k in range(m)), Vector()) / m)
        for k in range(m):
            faces.append((c0, (k + 1) % m, k))
            faces.append((c1, (n - 1) * m + k, (n - 1) * m + (k + 1) % m))
    ob = mesh_obj(name, verts, faces, mats)
    bm = bmesh.new(); bm.from_mesh(ob.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
    return ob

def circle_prof(r, n=12, sx=1.0, sy=1.0):
    return [(r * sx * math.cos(2 * math.pi * k / n), r * sy * math.sin(2 * math.pi * k / n)) for k in range(n)]

def rrect_prof(w, h, r, n=4):
    pts = []
    cs = [(w / 2 - r, h / 2 - r, 0), (-w / 2 + r, h / 2 - r, 90), (-w / 2 + r, -h / 2 + r, 180), (w / 2 - r, -h / 2 + r, 270)]
    for cx, cy, a0 in cs:
        for k in range(n + 1):
            a = math.radians(a0 + 90 * k / n)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts

def lathe(name, prof, seg=64, mats=(), sz=1.0):
    """prof: list of (r, h) from axis; revolves around local Z. Caps at r==0 points merge."""
    verts, faces = [], []
    m = len(prof)
    for i in range(seg):
        a = 2 * math.pi * i / seg
        for r, h in prof:
            verts.append(Vector((r * math.cos(a), r * math.sin(a) * sz, h)))
    for i in range(seg):
        a = i * m; b = ((i + 1) % seg) * m
        for k in range(m - 1):
            faces.append((a + k, b + k, b + k + 1, a + k + 1))
    ob = mesh_obj(name, verts, faces, mats)
    bm = bmesh.new(); bm.from_mesh(ob.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
    return ob

def outline(ob, mat_outline, thick=0.012):
    ob.data.materials.append(mat_outline)
    m = ob.modifiers.new('Outline', 'SOLIDIFY')
    m.thickness = thick; m.offset = 1.0; m.use_flip_normals = True; m.use_rim = False
    m.material_offset = len(ob.data.materials) - 1; m.use_quality_normals = True

# ------------------------------------------------------------- materials
def toon_group():
    g = bpy.data.node_groups.new('ToonCel', 'ShaderNodeTree')
    I = g.interface
    for n, t, d in [('Base', 'NodeSocketColor', (0.5, 0.5, 0.5, 1)), ('Mid', 'NodeSocketColor', (0.4, 0.4, 0.4, 1)),
                    ('Shadow', 'NodeSocketColor', (0.2, 0.2, 0.2, 1)), ('Rim', 'NodeSocketColor', (1, 0.42, 0, 1)),
                    ('RimStrength', 'NodeSocketFloat', 0.6), ('Spec', 'NodeSocketFloat', 0.0),
                    ('SpecSize', 'NodeSocketFloat', 0.2), ('SpecZMin', 'NodeSocketFloat', -10.0),
                    ('Emission', 'NodeSocketColor', (0, 0, 0, 1)), ('EmitStrength', 'NodeSocketFloat', 0.0)]:
        s = I.new_socket(n, in_out='INPUT', socket_type=t); s.default_value = d
    I.new_socket('Shader', in_out='OUTPUT', socket_type='NodeSocketShader')
    N, L = g.nodes, g.links
    gi = N.new('NodeGroupInput'); go = N.new('NodeGroupOutput')
    # --- diffuse cel bands (Shader to RGB) -----
    dif = N.new('ShaderNodeBsdfDiffuse'); dif.inputs['Color'].default_value = (1, 1, 1, 1)
    s2r = N.new('ShaderNodeShaderToRGB'); L.new(dif.outputs[0], s2r.inputs[0])
    bw = N.new('ShaderNodeRGBToBW'); L.new(s2r.outputs['Color'], bw.inputs[0])
    # band factor: 0 shadow, .5 mid, 1 lit
    rmp = N.new('ShaderNodeValToRGB'); cr = rmp.color_ramp; cr.interpolation = 'CONSTANT'
    cr.elements[0].position = 0.0; cr.elements[0].color = (0, 0, 0, 1)
    e = cr.elements.new(0.16); e.color = (0.5, 0.5, 0.5, 1)
    e = cr.elements.new(0.42); e.color = (1, 1, 1, 1)
    cr.elements.remove(cr.elements[-1]) if len(cr.elements) > 3 else None
    L.new(bw.outputs[0], rmp.inputs[0])
    sep = N.new('ShaderNodeSeparateColor'); L.new(rmp.outputs['Color'], sep.inputs[0])
    m1 = N.new('ShaderNodeMix'); m1.data_type = 'RGBA'
    mr1 = N.new('ShaderNodeMath'); mr1.operation = 'MULTIPLY'; mr1.inputs[1].default_value = 2.0; mr1.use_clamp = True
    L.new(sep.outputs[0], mr1.inputs[0])
    L.new(mr1.outputs[0], m1.inputs['Factor']); L.new(gi.outputs['Shadow'], m1.inputs['A']); L.new(gi.outputs['Mid'], m1.inputs['B'])
    m2 = N.new('ShaderNodeMix'); m2.data_type = 'RGBA'
    mr2 = N.new('ShaderNodeMath'); mr2.operation = 'MULTIPLY_ADD'; mr2.inputs[1].default_value = 2.0; mr2.inputs[2].default_value = -1.0; mr2.use_clamp = True
    L.new(sep.outputs[0], mr2.inputs[0])
    L.new(mr2.outputs[0], m2.inputs['Factor']); L.new(m1.outputs['Result'], m2.inputs['A']); L.new(gi.outputs['Base'], m2.inputs['B'])
    # --- glossy band (anime highlight) ---
    gl = N.new('ShaderNodeBsdfGlossy'); gl.inputs['Roughness'].default_value = 0.10
    s2 = N.new('ShaderNodeShaderToRGB'); L.new(gl.outputs[0], s2.inputs[0])
    bw2 = N.new('ShaderNodeRGBToBW'); L.new(s2.outputs['Color'], bw2.inputs[0])
    gt = N.new('ShaderNodeMath'); gt.operation = 'GREATER_THAN'; L.new(bw2.outputs[0], gt.inputs[0])
    L.new(gi.outputs['SpecSize'], gt.inputs[1])
    tcz = N.new('ShaderNodeTexCoord'); spz = N.new('ShaderNodeSeparateXYZ'); L.new(tcz.outputs['Object'], spz.inputs[0])
    zg = N.new('ShaderNodeMath'); zg.operation = 'GREATER_THAN'; L.new(spz.outputs['Z'], zg.inputs[0]); L.new(gi.outputs['SpecZMin'], zg.inputs[1])
    gz = N.new('ShaderNodeMath'); gz.operation = 'MULTIPLY'; L.new(gt.outputs[0], gz.inputs[0]); L.new(zg.outputs[0], gz.inputs[1])
    gm = N.new('ShaderNodeMath'); gm.operation = 'MULTIPLY'; L.new(gz.outputs[0], gm.inputs[0]); L.new(gi.outputs['Spec'], gm.inputs[1])
    # --- rim (fresnel x rim direction from back-right-top) ---
    lw = N.new('ShaderNodeLayerWeight'); lw.inputs['Blend'].default_value = 0.35
    geo = N.new('ShaderNodeNewGeometry')
    dot = N.new('ShaderNodeVectorMath'); dot.operation = 'DOT_PRODUCT'
    dot.inputs[1].default_value = Vector((0.75, 0.35, 0.55)).normalized()
    L.new(geo.outputs['Normal'], dot.inputs[0])
    rr = N.new('ShaderNodeMapRange'); rr.inputs['From Min'].default_value = 0.05; rr.inputs['From Max'].default_value = 0.35
    L.new(dot.outputs['Value'], rr.inputs['Value'])
    fr = N.new('ShaderNodeMapRange'); fr.inputs['From Min'].default_value = 0.55; fr.inputs['From Max'].default_value = 0.62
    L.new(lw.outputs['Facing'], fr.inputs['Value'])
    rm = N.new('ShaderNodeMath'); rm.operation = 'MULTIPLY'; L.new(rr.outputs[0], rm.inputs[0]); L.new(fr.outputs[0], rm.inputs[1])
    rm2 = N.new('ShaderNodeMath'); rm2.operation = 'MULTIPLY'; L.new(rm.outputs[0], rm2.inputs[0]); L.new(gi.outputs['RimStrength'], rm2.inputs[1])
    m3 = N.new('ShaderNodeMix'); m3.data_type = 'RGBA'; m3.blend_type = 'SCREEN'
    L.new(rm2.outputs[0], m3.inputs['Factor']); L.new(m2.outputs['Result'], m3.inputs['A']); L.new(gi.outputs['Rim'], m3.inputs['B'])
    m4 = N.new('ShaderNodeMix'); m4.data_type = 'RGBA'; m4.blend_type = 'ADD'
    L.new(gm.outputs[0], m4.inputs['Factor']); L.new(m3.outputs['Result'], m4.inputs['A']); m4.inputs['B'].default_value = (1, 0.93, 0.85, 1)
    # --- emission add ---
    em = N.new('ShaderNodeMix'); em.data_type = 'RGBA'; em.blend_type = 'ADD'
    L.new(gi.outputs['EmitStrength'], em.inputs['Factor']); L.new(m4.outputs['Result'], em.inputs['A']); L.new(gi.outputs['Emission'], em.inputs['B'])
    out = N.new('ShaderNodeEmission'); out.inputs['Strength'].default_value = 1.0
    L.new(em.outputs['Result'], out.inputs['Color']); L.new(out.outputs[0], go.inputs[0])
    return g

def toon_mat(name, base, mid=None, shadow=None, rim=None, rim_str=0.55, spec=0.0, spec_size=0.35,
             emit=None, emit_str=0.0, spec_zmin=-10.0):
    m = bpy.data.materials.new(name)
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear()
    gn = nt.nodes.new('ShaderNodeGroup'); gn.node_tree = TOON
    o = nt.nodes.new('ShaderNodeOutputMaterial')
    nt.links.new(gn.outputs[0], o.inputs['Surface'])
    b = srgb(base); mid = srgb(mid) if mid else tuple(c * 0.72 for c in b[:3]) + (1,)
    sh = srgb(shadow) if shadow else tuple(c * 0.45 for c in b[:3]) + (1,)
    gn.inputs['Base'].default_value = b; gn.inputs['Mid'].default_value = mid; gn.inputs['Shadow'].default_value = sh
    gn.inputs['Rim'].default_value = srgb(rim or '#FF7A1A'); gn.inputs['RimStrength'].default_value = rim_str
    gn.inputs['Spec'].default_value = spec; gn.inputs['SpecSize'].default_value = spec_size; gn.inputs['SpecZMin'].default_value = spec_zmin
    gn.inputs['Emission'].default_value = srgb(emit) if emit else (0, 0, 0, 1)
    gn.inputs['EmitStrength'].default_value = emit_str
    m.diffuse_color = b
    return m

def emit_mat(name, col, strength=1.0):
    m = bpy.data.materials.new(name)
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear()
    e = nt.nodes.new('ShaderNodeEmission'); e.inputs['Color'].default_value = srgb(col); e.inputs['Strength'].default_value = strength
    o = nt.nodes.new('ShaderNodeOutputMaterial'); nt.links.new(e.outputs[0], o.inputs['Surface'])
    m.diffuse_color = srgb(col)
    return m

def outline_mat():
    m = emit_mat('M_Outline', '#0B0A0E', 1.0)
    m.use_backface_culling = True
    try: m.use_backface_culling_shadow = True
    except Exception: pass
    return m

def eye_mat(name, aim=None):
    """procedural anime eye in eyeball object space (unit sphere, -Y forward)."""
    m = bpy.data.materials.new(name)
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear(); N, L = nt.nodes, nt.links
    tc = N.new('ShaderNodeTexCoord'); tc.object = aim
    sp = N.new('ShaderNodeSeparateXYZ'); L.new(tc.outputs['Object'], sp.inputs[0])
    cx = N.new('ShaderNodeCombineXYZ'); L.new(sp.outputs['X'], cx.inputs['X']); L.new(sp.outputs['Z'], cx.inputs['Y'])
    cxs = N.new('ShaderNodeVectorMath'); cxs.operation = 'SCALE'; cxs.inputs['Scale'].default_value = 0.80
    L.new(cx.outputs[0], cxs.inputs[0]); cx = cxs
    ln = N.new('ShaderNodeVectorMath'); ln.operation = 'LENGTH'; L.new(cx.outputs[0], ln.inputs[0])
    d = ln.outputs['Value']

    def ramp(src, stops, interp='LINEAR'):
        r = N.new('ShaderNodeValToRGB'); c = r.color_ramp; c.interpolation = interp
        c.elements[0].position, c.elements[0].color = stops[0][0], srgb(stops[0][1])
        c.elements[1].position, c.elements[1].color = stops[1][0], srgb(stops[1][1])
        for pos, col in stops[2:]:
            e = c.elements.new(pos); e.color = srgb(col)
        L.new(src, r.inputs[0]); return r.outputs['Color']
    # vertical gradient for iris (dark top -> warm amber bottom)
    zmap = N.new('ShaderNodeMapRange'); zmap.inputs['From Min'].default_value = 0.6; zmap.inputs['From Max'].default_value = -0.6
    L.new(sp.outputs['Z'], zmap.inputs['Value'])
    iris_v = ramp(zmap.outputs[0], [(0.0, '#160904'), (0.35, '#2E160A'), (0.7, '#5A3216'), (1.0, '#8E5A2C')])   # dark brown
    # radial: pupil / inner glow ring / iris / limbal ring
    radial = ramp(d, [(0.0, '#0A0503'), (0.24, '#0A0503'), (0.25, '#FFFFFF'), (0.40, '#FFFFFF'),
                      (0.50, '#C8C8C8'), (0.56, '#202020'), (0.585, '#101010'), (0.59, '#FFFFFF')], 'LINEAR')
    # iris color combine: multiply radial mask with iris gradient where d < .59
    iris_mask = N.new('ShaderNodeMath'); iris_mask.operation = 'LESS_THAN'; iris_mask.inputs[1].default_value = 0.59
    L.new(d, iris_mask.inputs[0])
    pup = N.new('ShaderNodeMath'); pup.operation = 'LESS_THAN'; pup.inputs[1].default_value = 0.245; L.new(d, pup.inputs[0])
    mul = N.new('ShaderNodeMix'); mul.data_type = 'RGBA'; mul.blend_type = 'MULTIPLY'; mul.inputs['Factor'].default_value = 1.0
    L.new(iris_v, mul.inputs['A']); L.new(radial, mul.inputs['B'])
    # pupil override
    pm = N.new('ShaderNodeMix'); pm.data_type = 'RGBA'; L.new(pup.outputs[0], pm.inputs['Factor'])
    L.new(mul.outputs['Result'], pm.inputs['A']); pm.inputs['B'].default_value = srgb('#080403')
    # sclera: white with soft cool shade at the top (lid shadow)
    sc = ramp(sp.outputs['Z'], [(0.0, '#FBF8F4'), (0.30, '#F4F0EC'), (0.55, '#B9B4C4'), (1.0, '#8E89A0')])
    front = N.new('ShaderNodeMath'); front.operation = 'LESS_THAN'; front.inputs[1].default_value = 0.0
    L.new(sp.outputs['Y'], front.inputs[0])
    im2 = N.new('ShaderNodeMath'); im2.operation = 'MULTIPLY'; L.new(iris_mask.outputs[0], im2.inputs[0]); L.new(front.outputs[0], im2.inputs[1])
    col = N.new('ShaderNodeMix'); col.data_type = 'RGBA'; L.new(im2.outputs[0], col.inputs['Factor'])
    L.new(sc, col.inputs['A']); L.new(pm.outputs['Result'], col.inputs['B'])
    # highlights (two catch-lights)
    last = col.outputs['Result']
    for (hx, hz, r, s) in [(-0.20, 0.24, 0.17, 1.0), (0.21, -0.25, 0.075, 0.95), (0.05, 0.30, 0.05, 0.8)]:
        off = N.new('ShaderNodeVectorMath'); off.operation = 'SUBTRACT'; off.inputs[1].default_value = (hx, hz, 0)
        L.new(cx.outputs[0], off.inputs[0])
        l2 = N.new('ShaderNodeVectorMath'); l2.operation = 'LENGTH'; L.new(off.outputs[0], l2.inputs[0])
        lt = N.new('ShaderNodeMath'); lt.operation = 'LESS_THAN'; lt.inputs[1].default_value = r; L.new(l2.outputs['Value'], lt.inputs[0])
        lf = N.new('ShaderNodeMath'); lf.operation = 'MULTIPLY'; L.new(lt.outputs[0], lf.inputs[0]); L.new(front.outputs[0], lf.inputs[1])
        hm = N.new('ShaderNodeMix'); hm.data_type = 'RGBA'; L.new(lf.outputs[0], hm.inputs['Factor'])
        L.new(last, hm.inputs['A']); hm.inputs['B'].default_value = (s, s, s, 1); last = hm.outputs['Result']
    em = N.new('ShaderNodeEmission'); L.new(last, em.inputs['Color'])
    o = N.new('ShaderNodeOutputMaterial'); L.new(em.outputs[0], o.inputs['Surface'])
    m.diffuse_color = (1, 1, 1, 1)
    return m

def vent_glow_mat():
    m = bpy.data.materials.new('M_VentGlow')
    try: m.use_nodes = True
    except Exception: pass
    nt = m.node_tree; nt.nodes.clear(); N, L = nt.nodes, nt.links
    tc = N.new('ShaderNodeTexCoord'); sp = N.new('ShaderNodeSeparateXYZ'); L.new(tc.outputs['Object'], sp.inputs[0])
    # object space of Slade_Face: mouth centre around (0, z=MOUTH_Z)
    cz = N.new('ShaderNodeMath'); cz.operation = 'SUBTRACT'; cz.inputs[1].default_value = MOUTH_Z; L.new(sp.outputs['Z'], cz.inputs[0])
    cmb = N.new('ShaderNodeCombineXYZ'); L.new(sp.outputs['X'], cmb.inputs['X']); L.new(cz.outputs[0], cmb.inputs['Y'])
    sc = N.new('ShaderNodeVectorMath'); sc.operation = 'MULTIPLY'; sc.inputs[1].default_value = (5.0, 9.0, 1); L.new(cmb.outputs[0], sc.inputs[0])
    ln = N.new('ShaderNodeVectorMath'); ln.operation = 'LENGTH'; L.new(sc.outputs[0], ln.inputs[0])
    r = N.new('ShaderNodeValToRGB'); c = r.color_ramp
    c.elements[0].position, c.elements[0].color = 0.0, srgb('#FFE2A0')
    c.elements[1].position, c.elements[1].color = 1.0, srgb('#B83A00')
    e = c.elements.new(0.45); e.color = srgb('#FF8A1E')
    L.new(ln.outputs['Value'], r.inputs[0])
    em = N.new('ShaderNodeEmission'); em.inputs['Strength'].default_value = 1.6; L.new(r.outputs['Color'], em.inputs['Color'])
    o = N.new('ShaderNodeOutputMaterial'); L.new(em.outputs[0], o.inputs['Surface'])
    m.diffuse_color = srgb('#FF8A1E')
    return m

def add_visor_shade(mat):
    """soft anime 'helmet shadow' band along the top of the visor window (object space z)."""
    nt = mat.node_tree; N, L = nt.nodes, nt.links
    gn = [n for n in N if n.type == 'GROUP'][0]
    out = [n for n in N if n.type == 'OUTPUT_MATERIAL'][0]
    tc = N.new('ShaderNodeTexCoord'); sp = N.new('ShaderNodeSeparateXYZ'); L.new(tc.outputs['Object'], sp.inputs[0])
    ax = N.new('ShaderNodeMath'); ax.operation = 'ABSOLUTE'; L.new(sp.outputs['X'], ax.inputs[0])
    zt = N.new('ShaderNodeMapRange'); zt.inputs['From Min'].default_value = 0.0; zt.inputs['From Max'].default_value = 0.6
    zt.inputs['To Min'].default_value = 0.268; zt.inputs['To Max'].default_value = 0.335; L.new(ax.outputs[0], zt.inputs['Value'])
    gt = N.new('ShaderNodeMath'); gt.operation = 'GREATER_THAN'; L.new(sp.outputs['Z'], gt.inputs[0]); L.new(zt.outputs[0], gt.inputs[1])
    sh = N.new('ShaderNodeEmission'); sh.inputs['Color'].default_value = srgb('#8E5436')
    mx = N.new('ShaderNodeMixShader'); L.new(gt.outputs[0], mx.inputs[0])
    L.new(gn.outputs[0], mx.inputs[1]); L.new(sh.outputs[0], mx.inputs[2])
    # v3: hint of short stubble just above the visor's bottom edge (speckle * soft band)
    x2 = N.new('ShaderNodeMath'); x2.operation = 'MULTIPLY'; L.new(ax.outputs[0], x2.inputs[0]); L.new(ax.outputs[0], x2.inputs[1])
    edge = N.new('ShaderNodeMath'); edge.operation = 'MULTIPLY_ADD'; edge.inputs[1].default_value = 0.20; edge.inputs[2].default_value = -0.135
    L.new(x2.outputs[0], edge.inputs[0])                                   # visor bottom ~ -0.135 + 0.2 x^2
    dz = N.new('ShaderNodeMath'); dz.operation = 'SUBTRACT'; L.new(sp.outputs['Z'], dz.inputs[0]); L.new(edge.outputs[0], dz.inputs[1])
    band = N.new('ShaderNodeMapRange'); band.inputs['From Min'].default_value = 0.075; band.inputs['From Max'].default_value = 0.02
    L.new(dz.outputs[0], band.inputs['Value'])
    nz = N.new('ShaderNodeTexNoise'); nz.inputs['Scale'].default_value = 140.0; nz.inputs['Detail'].default_value = 1.0
    L.new(tc.outputs['Object'], nz.inputs['Vector'])
    spk = N.new('ShaderNodeMapRange'); spk.inputs['From Min'].default_value = 0.50; spk.inputs['From Max'].default_value = 0.62
    L.new(nz.outputs['Fac'], spk.inputs['Value'])
    sf = N.new('ShaderNodeMath'); sf.operation = 'MULTIPLY_ADD'; sf.inputs[2].default_value = 0.0
    L.new(spk.outputs[0], sf.inputs[0]); sf.inputs[1].default_value = 0.55
    base_tint = N.new('ShaderNodeMath'); base_tint.operation = 'ADD'; L.new(sf.outputs[0], base_tint.inputs[0]); base_tint.inputs[1].default_value = 0.30
    fac = N.new('ShaderNodeMath'); fac.operation = 'MULTIPLY'; fac.use_clamp = True
    L.new(band.outputs[0], fac.inputs[0]); L.new(base_tint.outputs[0], fac.inputs[1])
    st = N.new('ShaderNodeEmission'); st.inputs['Color'].default_value = srgb('#5A3828')
    mx2 = N.new('ShaderNodeMixShader'); L.new(fac.outputs[0], mx2.inputs[0])
    L.new(mx.outputs[0], mx2.inputs[1]); L.new(st.outputs[0], mx2.inputs[2]); L.new(mx2.outputs[0], out.inputs['Surface'])

# ----------------------------------------------------------------- params
EYE_RAD = Vector((0.172, 0.090, 0.162))
EYE_C = {'L': Vector((0.285, -0.838, 0.050)), 'R': Vector((-0.285, -0.838, 0.050))}
MOUTH_Z = -0.50

# visor window outline (front projection, x>=0 half, from top centre clockwise)
# v3: angular visor - brow-line V at the top centre, sharp swept outer corners
VISOR_HALF = [(0.0, 0.352), (0.20, 0.388), (0.44, 0.430), (0.60, 0.442), (0.635, 0.425), (0.70, 0.30),
              (0.705, 0.16), (0.66, 0.035), (0.48, -0.075), (0.24, -0.112), (0.0, -0.122)]

def visor_loop(n_per=6):
    pts = [Vector((x, 0, z)) for x, z in VISOR_HALF]
    full = pts + [Vector((-p.x, 0, p.z)) for p in reversed(pts[1:-1])]
    return catmull(full, n_per, closed=True)

# ------------------------------------------------------------- face rig mesh
def eye_pt(side, th, ph, k):
    s = 1 if side == 'L' else -1
    th, ph = math.radians(th), math.radians(ph)
    c = EYE_C[side]
    return c + Vector((k * EYE_RAD.x * math.cos(ph) * math.sin(th) * s,
                       -k * EYE_RAD.y * math.cos(ph) * math.cos(th),
                       k * EYE_RAD.z * math.sin(ph)))

TH_IN, TH_OUT = -42.0, 47.0

def lid_edges(th, P):
    s = (th - TH_IN) / (TH_OUT - TH_IN)
    c = -4.0 + 12.0 * s                                      # upward canthal tilt (sharp, cool)
    inside = 0 < s < 1
    sc = max(0.0, min(1.0, s))
    U = 19.0 * (math.sin(math.pi * sc ** 0.85) ** 0.45) if inside else 0.0      # v3: almond, slightly hooded
    Lo = 9.5 * (math.sin(math.pi * sc ** 1.10) ** 0.80) if inside else 0.0
    # upper edge
    up_open = c + U * (1 + 0.80 * P['wide'])
    up_half = c + U * 0.30 * (math.sin(math.pi * sc) ** 0.25 if inside else 0) + 1.0
    up_closed = c - 0.45 * Lo - 0.5
    phu = up_open
    phu = lerp(phu, up_half, P['half'])
    phu = lerp(phu, c + U * 0.70, P['happy'])
    phu = lerp(phu, up_closed, P['close'])
    # lower edge
    phl = c - Lo * (1 + 0.60 * P['wide'])
    happy_l = c - Lo + (Lo + 0.80 * U) * (math.sin(math.pi * sc) ** 0.55 if inside else 0)
    phl = lerp(phl, happy_l, P['happy'])
    phl = lerp(phl, c - 0.35 * Lo, P['close'] * 0.6)
    if not inside:
        phu, phl = c - 2.5, c + 2.5     # overlap outside the corners
    return phu, phl, s, c

def build_face(P):
    """Returns (verts, faces, mat_index). Topology is constant; P changes positions only.
    mats: 0 skin, 1 lash(dark), 2 brow, 3 vent rim (black gloss), 4 vent glow, 5 crease"""
    V, F, MI = [], [], []

    def grid(rows, mat):
        base = len(V); nr = len(rows); nc = len(rows[0])
        for r in rows: V.extend(r)
        for i in range(nr - 1):
            for j in range(nc - 1):
                a = base + i * nc + j
                F.append((a, a + 1, a + nc + 1, a + nc)); MI.append(mat)

    for side in ('L', 'R'):
        p = P[side]
        cols = [lerp(-100, 100, i / 40) for i in range(41)]
        NR = 14
        up_rows, lo_rows = [[] for _ in range(NR)], [[] for _ in range(NR)]
        for th in cols:
            phu, phl, s, c = lid_edges(th, p)
            for r in range(NR):
                t = (r / (NR - 1)) ** 1.6
                up_rows[r].append(eye_pt(side, th, lerp(phu, 82.0, t), 1.035))
                lo_rows[r].append(eye_pt(side, th, lerp(phl, -82.0, t), 1.035))
        if side == 'R':
            up_rows = [list(reversed(r)) for r in up_rows]; lo_rows = [list(reversed(r)) for r in lo_rows]
        grid(up_rows, 0)
        grid([list(reversed(r)) for r in lo_rows], 0)
        # upper lash line + outer flick
        lcols = [lerp(TH_IN - 3, TH_OUT + 16, i / 30) for i in range(31)]   # kohl wing
        r0, r1 = [], []
        for th in lcols:
            phu, phl, s, c = lid_edges(min(max(th, TH_IN + 0.01), TH_OUT - 0.01), p)
            sc = (th - TH_IN) / (TH_OUT - TH_IN)
            w = 3.8 + 4.8 * smooth(sc)                         # thicker toward the outer corner
            if sc > 1:                                       # flick
                ex = (sc - 1) / (13 / (TH_OUT - TH_IN))
                phu = phu + 4 * ex; w = w * (1 - ex) + 0.5
            if sc < 0: w *= 0.6
            r0.append(eye_pt(side, th, phu - 0.8, 1.055))
            r1.append(eye_pt(side, th, phu + w, 1.055))
        if side == 'R': r0, r1 = list(reversed(r0)), list(reversed(r1))
        grid([r0, r1], 1)
        # lower kohl line (full length, light)
        r0, r1 = [], []
        for i in range(21):
            th = lerp(TH_IN + 0.06 * (TH_OUT - TH_IN), TH_OUT + 2, i / 20)
            phu, phl, s, c = lid_edges(min(th, TH_OUT - 0.01), p)
            w = 1.5 * math.sin(math.pi * min(i / 20, 1.0)) ** 0.6 + 0.5
            r0.append(eye_pt(side, th, phl - w, 1.05)); r1.append(eye_pt(side, th, phl + 0.3, 1.05))
        if side == 'R': r0, r1 = list(reversed(r0)), list(reversed(r1))
        grid([r1, r0], 1)
        # double-lid crease
        r0, r1 = [], []
        for i in range(21):
            th = lerp(TH_IN + 0.2 * (TH_OUT - TH_IN), TH_OUT - 2, i / 20)
            phu, phl, s, c = lid_edges(th, p)
            w = 1.9 * math.sin(math.pi * i / 20)
            base_ph = phu + 5.5                                # hooded lid fold sits close
            r0.append(eye_pt(side, th, base_ph, 1.045)); r1.append(eye_pt(side, th, base_ph + w + 0.05, 1.045))
        if side == 'R': r0, r1 = list(reversed(r0)), list(reversed(r1))
        grid([r0, r1], 5)

    # ---- brows (projected onto the skin) ----
    for side in ('L', 'R'):
        s = 1 if side == 'L' else -1
        b = P['brow' + side]
        n = 24
        top, bot = [], []
        for i in range(n + 1):
            u = i / n
            xi, xo = 0.072 - b['squeeze'], 0.475
            x = lerp(xi, xo, u)
            zi = 0.198 + b['in']; zo = 0.238 + b['out']
            z = lerp(zi, zo, u) + (0.020 + b['arch']) * math.sin(math.pi * u ** 0.8) - 0.014 * u
            w = lerp(0.100, 0.036, u ** 1.3)                   # thick, groomed
            if u > 0.88: w *= 1 - (u - 0.88) / 0.12 * 0.75     # sharp tapered tail
            slant = 0.010 * (1 - u)
            top.append((x * s, z + w * 0.55 + slant)); bot.append((x * s - 0.0, z - w * 0.45))
        def proj(pt, off):
            hit = SKIN_BVH.ray_cast(Vector((pt[0], -3, pt[1])), Vector((0, 1, 0)))
            loc, nor = hit[0], hit[1]
            if loc is None: return Vector((pt[0], -0.9, pt[1]))
            return loc + nor * off
        ft = [proj(q, 0.016) for q in top]; fb = [proj(q, 0.016) for q in bot]
        bt = [proj(q, -0.004) for q in top]; bb = [proj(q, -0.004) for q in bot]
        if side == 'R':
            ft, fb, bt, bb = [list(reversed(a)) for a in (ft, fb, bt, bb)]
        grid([fb, ft], 2); grid([ft, bt], 2); grid([bt, bb], 2); grid([bb, fb], 2)
        # end caps
        for k in (0, n):
            a = len(V); V.extend([fb[k], ft[k], bt[k], bb[k]])
            F.append((a, a + 1, a + 2, a + 3) if k == n else (a + 3, a + 2, a + 1, a)); MI.append(2)

    # ---- mouth vent (projected onto the mask) ----
    m = P['mouth']
    NV = 48
    def shape(W, H, n, k):
        a = 2 * math.pi * k / NV
        c, s_ = math.cos(a), math.sin(a)
        x = W * math.copysign(abs(c) ** (2 / n), c)
        z = H * math.copysign(abs(s_) ** (2 / n), s_) + m.get('tilt', 0.0) * x
        return x, z
    def mproj(x, z, off):
        hit = MASK_BVH.ray_cast(Vector((x, -3, MOUTH_Z + z)), Vector((0, 1, 0)))
        loc, nor = hit[0], hit[1]
        if loc is None: return Vector((x, -0.8, MOUTH_Z + z))
        return loc + nor * off
    W, H, n = m['W'], m['H'], m['n']
    rim_o = [mproj(*shape(W + 0.034, H + 0.028, n, k), 0.008) for k in range(NV)]
    rim_t = [mproj(*shape(W + 0.012, H + 0.010, n, k), 0.024) for k in range(NV)]
    rim_i = [mproj(*shape(W, H, n, k), 0.020) for k in range(NV)]
    wall = [mproj(*shape(W * 0.97, H * 0.92, n, k), 0.006) for k in range(NV)]
    under = [mproj(*shape(W + 0.034, H + 0.028, n, k), -0.004) for k in range(NV)]
    def ring(a, b, mat):
        base = len(V); V.extend(a); V.extend(b)
        for k in range(NV):
            F.append((base + k, base + (k + 1) % NV, base + NV + (k + 1) % NV, base + NV + k)); MI.append(mat)
    ring(under, rim_o, 3); ring(rim_o, rim_t, 3); ring(rim_t, rim_i, 3); ring(rim_i, wall, 3)
    # glowing core (fan)
    ctr = mproj(0, 0, 0.004)
    base = len(V); V.extend(wall); V.append(ctr)
    for k in range(NV):
        F.append((base + NV, base + k, base + (k + 1) % NV)); MI.append(4)
    # grille "teeth" bars (collapse to nothing unless bars>0)
    nb = 7
    for i in range(nb):
        x = lerp(-W * 0.78, W * 0.78, i / (nb - 1))
        hw = 0.006 + 0.004 * m['bars']
        hh = (H * 0.95) * m['bars'] + 1e-4
        tz = m.get('tilt', 0.0) * x
        o3 = 0.003 + 0.010 * m['bars']
        q = [mproj(x - hw, tz - hh, o3), mproj(x + hw, tz - hh, o3), mproj(x + hw, tz + hh, o3), mproj(x - hw, tz + hh, o3)]
        a = len(V); V.extend(q); F.append((a, a + 1, a + 2, a + 3)); MI.append(3)
    return V, F, MI

def default_params():
    # v3 confident rest: slightly hooded lids, inner brows a touch low and focused, small smirk on the vent
    eye = dict(close=0.0, wide=0.0, half=0.16, happy=0.0)
    brow = dict(**{'in': -0.014, 'out': 0.004}, arch=0.0, squeeze=0.004)
    return {'L': dict(eye), 'R': dict(eye), 'browL': dict(brow), 'browR': dict(brow),
            'mouth': dict(MOUTHS['mouth_A'])}

MOUTHS = {
    'mouth_A': dict(W=0.105, H=0.007, n=4.0, bars=0.0, tilt=0.11),   # rest: thin glowing slit, smirk
    'mouth_B': dict(W=0.105, H=0.034, n=3.0, bars=0.0, tilt=0.08),   # small
    'mouth_C': dict(W=0.185, H=0.078, n=3.2, bars=0.0, tilt=0.03),   # wide open (hype)
    'mouth_D': dict(W=0.070, H=0.080, n=2.0, bars=0.0, tilt=0.0),    # round "O"
    'mouth_E': dict(W=0.170, H=0.036, n=5.0, bars=1.0, tilt=0.0),    # teeth / hiss grille
}

def key_params(name):
    P = default_params()
    if name in MOUTHS: P['mouth'] = dict(MOUTHS[name])
    elif name == 'blink_L': P['L']['close'] = 1.0
    elif name == 'blink_R': P['R']['close'] = 1.0
    elif name == 'eyes_wide':
        for s in 'LR': P[s]['wide'] = 1.0; P[s]['half'] = 0.0
    elif name == 'eyes_happy':
        for s in 'LR': P[s]['happy'] = 1.0; P[s]['half'] = 0.0
    elif name == 'eyes_half':
        for s in 'LR': P[s]['half'] = 1.0
    elif name.startswith('brow_up_'):
        b = P['brow' + name[-1]]; b['in'] = 0.092; b['out'] = 0.078; b['arch'] = 0.024; b['squeeze'] = 0.0
    elif name.startswith('brow_down_'):
        b = P['brow' + name[-1]]; b['in'] = -0.060; b['out'] = -0.022; b['arch'] = -0.012
    elif name == 'brow_angry':
        for s in 'LR':
            b = P['brow' + s]; b['in'] = -0.082; b['out'] = 0.036; b['squeeze'] = 0.030; b['arch'] = -0.020
    elif name == 'brow_sad':
        for s in 'LR':
            b = P['brow' + s]; b['in'] = 0.088; b['out'] = -0.036; b['arch'] = -0.026; b['squeeze'] = 0.010
    return P

SHAPE_KEYS = ['mouth_A', 'mouth_B', 'mouth_C', 'mouth_D', 'mouth_E', 'blink_L', 'blink_R',
              'eyes_wide', 'eyes_happy', 'eyes_half', 'brow_up_L', 'brow_up_R',
              'brow_down_L', 'brow_down_R', 'brow_angry', 'brow_sad']

EXPRESSIONS = {   # v3: confident default, sharper angry, bigger hype
    'neutral': {'keys': {}, 'head': [3, 0, -2], 'eyes': [0, 0]},
    'happy':   {'keys': {'eyes_happy': 1.0, 'brow_up_L': 0.5, 'brow_up_R': 0.5, 'mouth_B': 0.9}, 'head': [6, 0, -7], 'eyes': [0, 0]},
    'hype':    {'keys': {'eyes_wide': 1.0, 'brow_up_L': 1.0, 'brow_up_R': 1.0, 'mouth_C': 1.0}, 'head': [12, 0, 8], 'eyes': [0, 2]},
    'shock':   {'keys': {'eyes_wide': 1.0, 'brow_up_L': 1.0, 'brow_up_R': 1.0, 'brow_sad': 0.3, 'mouth_D': 1.0}, 'head': [-6, 0, 0], 'eyes': [0, 0]},
    'smug':    {'keys': {'eyes_half': 1.0, 'brow_up_L': 1.0, 'brow_down_R': 0.9, 'mouth_E': 0.3}, 'head': [7, -10, 9], 'eyes': [-8, 0]},
    'sad':     {'keys': {'brow_sad': 1.0, 'eyes_half': 0.5, 'mouth_B': 0.3}, 'head': [-12, 0, -6], 'eyes': [0, -8]},
    'angry':   {'keys': {'brow_angry': 1.0, 'brow_down_L': 0.4, 'brow_down_R': 0.4, 'eyes_half': 0.55, 'mouth_E': 1.0}, 'head': [-9, 0, 0], 'eyes': [0, 2]},
}

# torso creases: (x0, z0, x1, z1, depth, width), mirrored
JACKET_FOLDS = [(1.22, -2.15, 0.88, -2.85, 0.030, 0.045), (0.95, -2.95, 0.80, -3.70, 0.026, 0.040),
                (0.20, -2.62, 0.75, -2.50, 0.018, 0.030), (0.25, -3.35, 0.10, -3.95, 0.016, 0.030)]

# ------------------------------------------------------------- v3 arms / hands / khopesh
JOINTS = {sg: dict(sh=Vector((sg * 1.42, 0.17, -1.96)), el=Vector((sg * 1.58, 0.20, -3.12)),
                   wr=Vector((sg * 1.64, 0.14, -4.10)), tip=Vector((sg * 1.64, 0.13, -4.62))) for sg in (1, -1)}
HS = 1.32     # v4: bigger, clearer gloved hands

def hand_frame(sg):
    """wrist W, finger dir d0, thumb dir t0, palm normal n0 (rest pose)."""
    W = JOINTS[sg]['wr']; d0 = (JOINTS[sg]['tip'] - W).normalized()
    n0 = Vector((-sg, 0, 0)); n0 = (n0 - d0 * n0.dot(d0)).normalized()
    t0 = n0.cross(d0) if sg > 0 else d0.cross(n0)
    return W, d0, t0.normalized(), n0

# finger curls per joint (deg) for index, middle, ring, pinky; spread (deg); thumb segment dirs in (a=d, b=t, c=n)
HAND_POSES = {
    'relaxed': dict(curl=[[14, 20, 12], [18, 24, 14], [22, 28, 16], [26, 32, 18]], spread=[5, 0, -5, -10],
                    thumb=[(0.55, 0.75, 0.25), (0.80, 0.50, 0.30)]),
    'open':    dict(curl=[[0, 3, 2], [0, 3, 2], [0, 4, 2], [2, 4, 2]], spread=[11, 2, -8, -18],
                    thumb=[(0.30, 0.94, -0.05), (0.55, 0.83, -0.05)]),
    'fist':    dict(curl=[[88, 100, 70], [90, 102, 70], [90, 102, 70], [88, 100, 70]], spread=[2, 0, -2, -4],
                    thumb=[(0.40, 0.40, 0.82), (0.45, -0.55, 0.70)]),
    'point':   dict(curl=[[0, 2, 0], [90, 102, 70], [90, 102, 70], [88, 100, 70]], spread=[3, 0, -2, -4],
                    thumb=[(0.40, 0.40, 0.82), (0.50, -0.45, 0.74)]),
}
FINGERS = [(0.100, [0.115, 0.075, 0.060], 0.0315), (0.034, [0.125, 0.082, 0.066], 0.0325),
           (-0.032, [0.118, 0.076, 0.062], 0.0305), (-0.096, [0.094, 0.062, 0.052], 0.027)]

def hand_geo(sg, HP):
    """constant topology glove mesh: palm superellipsoid + 4 fingers + thumb."""
    W, d0, t0, n0 = hand_frame(sg)
    def P(a, b, c): return W + d0 * a + t0 * b + n0 * c
    V, F = [], []
    # palm
    nu, nv = 20, 14
    base = len(V)
    for j in range(nv + 1):
        ph = -math.pi / 2 + math.pi * j / nv
        for i in range(nu):
            th = 2 * math.pi * i / nu
            ca, sa = math.cos(ph), math.sin(ph)
            e = 0.65
            x = math.copysign(abs(sa) ** e, sa)
            y = math.copysign(abs(ca * math.cos(th)) ** e, ca * math.cos(th))
            z = math.copysign(abs(ca * math.sin(th)) ** e, ca * math.sin(th))
            V.append(P(0.165 + 0.150 * x, 0.136 * y, -0.008 + 0.066 * z))
    for j in range(nv):
        for i in range(nu):
            a = base + j * nu + i; b = base + j * nu + (i + 1) % nu
            F.append((a, b, b + nu, a + nu))
    RING = 8
    def tube(pts, frames, rads):
        b0 = len(V)
        for p, (u, w), r in zip(pts, frames, rads):
            for k in range(RING):
                an = 2 * math.pi * k / RING
                V.append(p + (u * math.cos(an) + w * math.sin(an)) * r)
        n = len(pts)
        for j in range(n - 1):
            for k in range(RING):
                a = b0 + j * RING + k; b = b0 + j * RING + (k + 1) % RING
                F.append((a, b, b + RING, a + RING))
        tip = len(V); V.append(pts[-1] + (pts[-1] - pts[-2]).normalized() * rads[-1] * 0.9)
        last = b0 + (n - 1) * RING
        for k in range(RING):
            F.append((last + k, last + (k + 1) % RING, tip))
    for fi, (boff, lens, rad) in enumerate(FINGERS):
        curls = HP['curl'][fi]; spr = math.radians(HP['spread'][fi])
        # local finger axes: dir in (a,b) spread, bends toward +c (palm)
        da = d0 * math.cos(spr) + t0 * math.sin(spr); side = (t0 * math.cos(spr) - d0 * math.sin(spr))
        p = P(0.275, boff, 0.004); phi = 0.0
        pts, frs, rr = [], [], []
        pts.append(p - da * 0.04); frs.append((side, n0)); rr.append(rad * 1.05)
        for si, L in enumerate(lens):
            phi += math.radians(curls[si])
            dirv = da * math.cos(phi) + n0 * math.sin(phi)
            up = n0 * math.cos(phi) - da * math.sin(phi)
            for k in range(1, 4):
                pts.append(p + dirv * (L * k / 3)); frs.append((side, up)); rr.append(rad * (1.0 - 0.10 * si - 0.03 * k / 3))
            p = p + dirv * L
        tube(pts, frs, rr)
    # thumb
    p = P(0.07, 0.105, 0.035); pts, frs, rr = [p - (t0 * 0.03)], [], [0.042]
    v0 = HP['thumb'][0]; dv0 = (d0 * v0[0] + t0 * v0[1] + n0 * v0[2]).normalized()
    side0 = dv0.cross(n0).normalized() if abs(dv0.dot(n0)) < 0.95 else d0
    frs.append((side0, dv0.cross(side0).normalized()))
    for si, (L, v) in enumerate(zip([0.10, 0.075], HP['thumb'])):
        dv = (d0 * v[0] + t0 * v[1] + n0 * v[2]).normalized()
        sd_ = dv.cross(n0 if abs(dv.dot(n0)) < 0.95 else d0).normalized(); up = dv.cross(sd_).normalized()
        for k in range(1, 4):
            pts.append(p + dv * (L * k / 3)); frs.append((sd_, up)); rr.append(0.040 - 0.004 * si - 0.002 * k)
        p = p + dv * L
    tube(pts, frs, rr)
    V = [W + (v - W) * HS for v in V]
    return V, F

def build_khopesh(M, fold_mat_ref=None):
    """modern khopesh in the right fist. local frame: x=v (knuckle side), y=w (palm normal), z=u (blade axis, thumb side)."""
    W, d0, t0, n0 = hand_frame(-1)
    Gc = W + (d0 * 0.33 + n0 * 0.10) * HS
    Msw = Matrix((d0, n0, t0)).transposed().to_4x4(); Msw.translation = Gc + t0 * 0.16
    parts = []
    # v4 khopesh: straight grip, guard, straight neck, then a broad crescent blade (convex cutting edge) ending in a hook
    # centreline in (u = blade axis, v = edge side)
    CL = [(0.04, 0.0), (0.40, 0.0), (0.60, 0.05), (0.84, 0.15), (1.08, 0.15), (1.28, 0.05), (1.42, -0.11),
          (1.48, -0.27), (1.44, -0.38)]
    cl = catmull([Vector((u, v, 0)) for u, v in CL], 8)
    nseg = len(cl); outer, inner, edge = [], [], []
    for i, c in enumerate(cl):
        tng = (cl[min(i + 1, nseg - 1)] - cl[max(i - 1, 0)]).normalized()
        nrm = Vector((-tng.y, tng.x, 0))                 # convex (outer) side
        t = i / (nseg - 1)
        if t < 0.20: w = 0.080
        elif t < 0.55: w = lerp(0.080, 0.44, smooth((t - 0.20) / 0.35))
        else: w = 0.44 * (1 - smooth((t - 0.55) / 0.45)) ** 0.65 + 0.006
        outer.append(c + nrm * w * 0.70); inner.append(c - nrm * w * 0.30)
        if t > 0.16: edge.append(c + nrm * (w * 0.70 + 0.006))
    # hooked tip: last inner points pulled back toward the handle
    for k in range(1, 4):                       # small hooked tip
        inner[-k] = inner[-k] + Vector((-0.015 * k, 0.02 * k, 0))
    loop2d = outer + list(reversed(inner[1:-1]))
    bm = bmesh.new()
    vs = [bm.verts.new((p.y, 0.0, p.x)) for p in loop2d]
    f = bm.faces.new(vs)
    ex = bmesh.ops.extrude_face_region(bm, geom=[f])
    nv_ = [e for e in ex['geom'] if isinstance(e, bmesh.types.BMVert)]
    bmesh.ops.translate(bm, verts=nv_, vec=(0, 0.045, 0))
    bmesh.ops.translate(bm, verts=bm.verts, vec=(0, -0.0225, 0))
    bmesh.ops.triangulate(bm, faces=[fc for fc in bm.faces if len(fc.verts) > 4], ngon_method='EAR_CLIP')
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new('Slade_Khopesh'); bm.to_mesh(me); bm.free()
    blade = link(bpy.data.objects.new('Slade_Khopesh', me)); me.materials.append(toon_mat('M_Blade', '#4A4D5C', '#383A46', '#26272F', rim='#FF8A2A', rim_str=0.9, spec=0.9, spec_size=1.6))
    bv = blade.modifiers.new('bevel', 'BEVEL'); bv.width = 0.008; bv.segments = 2; bv.limit_method = 'ANGLE'
    apply_mods(blade)
    blade.data.polygons.foreach_set('use_smooth', [False] * len(blade.data.polygons))
    parts.append(blade)
    epts = [Vector((p.y, 0.0, p.x)) for p in edge]
    parts.append(sweep('Slade_KhopeshEdge', epts, rrect_prof(0.030, 0.056, 0.010, 2), ups=[Vector((0, 1, 0))] * len(epts), mats=[M['led']]))
    # orange fuller groove along the spine of the crescent
    fl = [Vector(((c - (Vector((-(cl[min(i + 1, nseg - 1)] - cl[max(i - 1, 0)]).normalized().y, (cl[min(i + 1, nseg - 1)] - cl[max(i - 1, 0)]).normalized().x, 0))) * 0.0).y + 0.0, 0.0, c.x))
          for i, c in enumerate(cl) if 0.25 < i / (nseg - 1) < 0.80]
    parts.append(sweep('Slade_KhopeshFuller', fl, rrect_prof(0.016, 0.054, 0.006, 2), ups=[Vector((0, 1, 0))] * len(fl), mats=[M['orange']]))
    # guard: flat crossbar along v + collar ring
    gpts = [Vector((v, 0.0, 0.015)) for v in (-0.17, 0.0, 0.17)]
    parts.append(sweep('Slade_KhopeshGuard', gpts, rrect_prof(0.050, 0.075, 0.018, 2), ups=[Vector((0, 0, 1))] * 3, mats=[M['orange']]))
    parts.append(lathe('Slade_KhopeshCollar', [(0.0, 0.03), (0.055, 0.03), (0.062, 0.05), (0.050, 0.075), (0.0, 0.075)], 24, [M['black']]))
    grip = lathe('Slade_KhopeshGrip', [(0.0, -0.36), (0.044, -0.36)] + [(0.042 + 0.005 * (k % 2), -0.35 + 0.35 * k / 12) for k in range(13)] + [(0.0, 0.0)], 24, [M['black']])
    parts.append(grip)
    parts.append(lathe('Slade_KhopeshPommelRing', [(0.0, -0.40), (0.060, -0.40), (0.064, -0.38), (0.060, -0.36), (0.0, -0.36)], 24, [M['orange']]))
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, radius=1.0, location=(0, 0, 0))
    pm = bpy.context.active_object; pm.name = 'Slade_KhopeshScarab'; pm.data.materials.append(M['orange'])
    for v in pm.data.vertices: v.co = Vector((v.co.x * 0.075, v.co.y * 0.052, v.co.z * 0.095 - 0.48))
    set_smooth(pm); parts.append(pm)
    for sgn in (1, -1):    # scarab wings + legs (gold), split line (dark)
        parts.append(sweep('Slade_KhopeshScarabWing', [Vector((sgn * 0.06, 0.0, -0.43)), Vector((sgn * 0.10, 0.0, -0.45)), Vector((sgn * 0.11, 0.0, -0.50))],
                           circle_prof(0.010, 6), mats=[M['gold']]))
    parts.append(sweep('Slade_KhopeshScarabSplit', [Vector((0, -0.053, -0.42)), Vector((0, -0.053, -0.56))], circle_prof(0.007, 6), mats=[M['lash']]))
    parts.append(sweep('Slade_KhopeshScarabSplit', [Vector((0, 0.053, -0.42)), Vector((0, 0.053, -0.56))], circle_prof(0.007, 6), mats=[M['lash']]))
    for ob in parts:
        ob.matrix_world = Msw @ ob.matrix_world
    return parts

# ================================================================== BUILD
def build():
    global TOON, SKIN_BVH, MASK_BVH
    clear_scene()
    sc = bpy.context.scene
    TOON = toon_group()
    M = {
        'helmet': toon_mat('M_Helmet', '#2C2D36', '#1E1F27', '#131419', rim='#FF7A1A', rim_str=0.75, spec=0.7, spec_size=2.2, spec_zmin=0.62),
        'mask': toon_mat('M_Mask', '#202129', '#17181E', '#0F1015', rim='#FF7A1A', rim_str=0.6, spec=0.3, spec_size=2.0),
        'skin': toon_mat('M_Skin', '#B87A55', '#A2663F', '#86502F', rim='#FFA860', rim_str=0.25),   # warm Egyptian brown
        'orange': toon_mat('M_Orange', '#FF6A00', '#E05200', '#B33F00', rim='#FFC080', rim_str=0.5, spec=0.35, spec_size=1.8, emit='#FF6A00', emit_str=0.18),
        'orange_glow': toon_mat('M_OrangeGlow', '#FF7A10', '#FF6A00', '#E05200', rim='#FFD0A0', rim_str=0.4, emit='#FF7A10', emit_str=0.55),
        'black': toon_mat('M_Black', '#25262D', '#1A1B21', '#101116', rim='#FF7A1A', rim_str=0.6, spec=0.35, spec_size=2.2),
        'jacket': toon_mat('M_Jacket', '#2A2B35', '#1F2028', '#15161B', rim='#FF7A1A', rim_str=1.0, spec=0.0),
        'lash': toon_mat('M_Lash', '#0D0908', '#0B0807', '#080606', rim_str=0.0),
        'brow': toon_mat('M_Brow', '#140E0C', '#110C0A', '#0C0908', rim_str=0.0),
        'crease': toon_mat('M_Crease', '#6E4029', '#653A25', '#5A3320', rim_str=0.0),
        'led': emit_mat('M_LED', '#FF8A20', 2.2),
        'skin_flat': emit_mat('M_SkinLid', '#B87A55', 1.0),
        'gold': emit_mat('M_GoldLine', '#FFA33A', 1.15),   # orange-gold glyph lines
        'outline': outline_mat(),
    }

    # ---- helper surfaces for projection ----
    helper = sphere_grid('_helper_outer', 1.0)
    helper_mask = sphere_grid('_helper_mask', 1.018)
    skin = sphere_grid('Slade_Skin', 0.965, mats=[M['skin']])
    dg = bpy.context.evaluated_depsgraph_get()
    HELM_BVH = BVHTree.FromObject(helper, dg)
    MASK_BVH = BVHTree.FromObject(helper_mask, dg)

    # eye sockets: push skin around the eyes back a touch so lids read as lids
    me = skin.data
    for v in me.vertices:
        for side in 'LR':
            c = EYE_C[side]
            d = Vector(((v.co.x - c.x) / 0.21, 0, (v.co.z - c.z) / 0.17)).length
            if d < 1 and v.co.y < -0.5:
                v.co.y += 0.012 * (1 - smooth(d)) ** 1.5
    SKIN_BVH = BVHTree.FromObject(skin, bpy.context.evaluated_depsgraph_get())
    add_visor_shade(M['skin'])

    # ---- helmet shell with visor window ----
    helm = sphere_grid('Slade_Helmet', 1.0, mats=[M['helmet'], emit_mat('M_VisorWall', '#7A4A30', 1.0)])
    loop = visor_loop(8)
    cut_v = [Vector((p.x, -2.5, p.z)) for p in loop] + [Vector((p.x, -0.2, p.z)) for p in loop]
    n = len(loop)
    cut_f = [tuple(range(n))[::-1], tuple(range(n, 2 * n))] + [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    cutter = mesh_obj('_cut_visor', cut_v, cut_f)
    bm = bmesh.new(); bm.from_mesh(cutter.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(cutter.data); bm.free()
    bo = helm.modifiers.new('cut', 'BOOLEAN'); bo.object = cutter; bo.operation = 'DIFFERENCE'
    so = helm.modifiers.new('thick', 'SOLIDIFY'); so.thickness = 0.035; so.offset = -1; so.material_offset_rim = 1
    apply_mods(helm); set_smooth(helm)
    cutter.hide_render = True; cutter.hide_viewport = True

    # ---- lower-face mask plate ----
    mask = sphere_grid('Slade_Mask', 1.018, mats=[M['mask']])
    mpts = [(0.0, -0.10), (0.30, -0.085), (0.56, -0.04), (0.70, 0.06), (0.80, -0.10), (0.74, -0.42), (0.52, -0.70), (0.25, -0.98), (0.0, -1.16)]
    mm = [Vector((x, 0, z)) for x, z in mpts]
    mfull = mm + [Vector((-p.x, 0, p.z)) for p in reversed(mm[1:-1])]
    mloop = catmull(mfull, 6, closed=True)
    n = len(mloop)
    cv = [Vector((p.x, -2.5, p.z)) for p in mloop] + [Vector((p.x, 0.15, p.z)) for p in mloop]
    cf = [tuple(range(n))[::-1], tuple(range(n, 2 * n))] + [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    mcut = mesh_obj('_cut_mask', cv, cf)
    bm = bmesh.new(); bm.from_mesh(mcut.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(mcut.data); bm.free()
    bo = mask.modifiers.new('cut', 'BOOLEAN'); bo.object = mcut; bo.operation = 'INTERSECT'
    so = mask.modifiers.new('thick', 'SOLIDIFY'); so.thickness = 0.02; so.offset = -1
    bv = mask.modifiers.new('bevel', 'BEVEL'); bv.width = 0.006; bv.segments = 2; bv.limit_method = 'ANGLE'
    apply_mods(mask); set_smooth(mask)
    mcut.hide_render = True; mcut.hide_viewport = True

    # ---- visor rim (orange) ----
    rpath, rups = [], []
    for p in visor_loop(10):
        hit = HELM_BVH.ray_cast(Vector((p.x, -3, p.z)), Vector((0, 1, 0)))
        loc, nor = hit[0], hit[1]
        rpath.append(loc + nor * 0.004); rups.append(nor)
    rim = sweep('Slade_VisorRim', rpath, rrect_prof(0.074, 0.042, 0.018, 3), closed=True, ups=rups, mats=[M['orange_glow']])

    # ---- crest: forehead panel + fin ----
    def panel(name, az_rng, el_rng, off, thick, mat, nu=16, nv=24, base_scale=1.0):
        verts, faces = [], []
        for side_off in (off + thick, off):
            for j in range(nv + 1):
                el = lerp(el_rng[0], el_rng[1], j / nv)
                a0, a1 = az_rng(el)
                for i in range(nu + 1):
                    az = lerp(a0, a1, i / nu)
                    p, nn = head_surf(az, el, side_off, base_scale)
                    verts.append(p)
        W = nu + 1; layer = W * (nv + 1)
        for j in range(nv):
            for i in range(nu):
                a = j * W + i
                faces.append((a, a + 1, a + W + 1, a + W))
                b = layer + a
                faces.append((b + W, b + W + 1, b + 1, b))
        border = [(0, i) for i in range(nu)] + [(j, nu) for j in range(nv)] + [(nv, nu - i) for i in range(nu)] + [(nv - j, 0) for j in range(nv)]
        for k in range(len(border)):
            j0, i0 = border[k]; j1, i1 = border[(k + 1) % len(border)]
            a = j0 * W + i0; b = j1 * W + i1
            faces.append((b, a, layer + a, layer + b))
        ob = mesh_obj(name, verts, faces, [mat])
        bm = bmesh.new(); bm.from_mesh(ob.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
        bv = ob.modifiers.new('bevel', 'BEVEL'); bv.width = 0.008; bv.segments = 2; bv.limit_method = 'ANGLE'
        apply_mods(ob); set_smooth(ob)
        return ob

    # v3 crest: falcon-head arrow on the forehead + a sleek swept nemes/falcon fin (modern, not a costume)
    def crest_w(el):
        if el < 44: return lerp(0.6, 15.0, smooth((el - 27) / 17) ** 0.9)
        return lerp(15.0, 4.0, smooth((el - 44) / 24))
    crest = panel('Slade_CrestPanel', lambda el: (-crest_w(el), crest_w(el)), (27.0, 68.0), 0.0, 0.022, M['orange'])
    fpath, fups, fsc = [], [], []
    N_F = 64
    for i in range(N_F + 1):
        t = i / N_F
        el = lerp(46.0, 168.0, t)
        p, nn = head_surf(0.0, el, 0.0)
        h = 0.03 + 0.17 * smooth(t / 0.16) * (1 - smooth((t - 0.20) / 0.80)) ** 0.75
        fpath.append(p + nn * (h * 0.5 - 0.004)); fups.append(nn); fsc.append((lerp(0.060, 0.026, t), h))
    fin_prof = [(0.5, -0.5), (0.5, 0.20), (0.12, 0.5), (-0.12, 0.5), (-0.5, 0.20), (-0.5, -0.5)]
    fin = sweep('Slade_CrestFin', fpath, fin_prof, ups=fups, scales=fsc, mats=[M['orange']])
    epath = [p + u * (s_[1] * 0.5 + 0.002) for p, u, s_ in zip(fpath, fups, fsc)]
    fin_edge = sweep('Slade_FinGlow', epath[3:-3], circle_prof(0.009, 8), ups=fups[3:-3], mats=[M['led']])
    # nemes-style stripes: two thin lines per side from the visor's outer corner, sweeping back and down
    stripes = []
    for sgn in (1, -1):
        for k in range(2):
            path, ups = [], []
            for i in range(40):
                t = i / 39
                az = sgn * lerp(36.0 + 4 * k, 158.0, t)
                el = lerp(30.0 + 9.0 * k, 2.0 + 10.0 * k, smooth(t) ** 0.9)
                p, nn = head_surf(az, el, 0.010)
                path.append(p); ups.append(nn)
            stripes.append(sweep('Slade_NemesStripe', path, rrect_prof(0.030, 0.014, 0.006, 2), ups=ups, mats=[M['orange']]))

    # cheek accents (orange, mirrored)
    cheeks = []
    for s in (1, -1):
        ob = panel('Slade_Cheek_' + ('L' if s > 0 else 'R'),
                   (lambda el, s=s: tuple(sorted((s * lerp(52, 70, smooth((el + 58) / 40)), s * lerp(76, 84, smooth((el + 58) / 40)))))),
                   (-58.0, -20.0), 0.012, 0.016, M['orange'], nu=8, nv=12)
        cheeks.append(ob)

    # ---- mask seam/plates: vertical centre ridge on the mask ----
    spath, sups = [], []
    for i in range(21):
        z = lerp(-0.20, -0.92, i / 20)
        hit = MASK_BVH.ray_cast(Vector((0, -3, z)), Vector((0, 1, 0)))
        if hit[0] is None: continue
        spath.append(hit[0] + hit[1] * 0.0); sups.append(hit[1])
    seam = None

    # ---- face rig mesh (lids, lashes, brows, vent) with shape keys ----
    V, F, MI = build_face(default_params())
    face = mesh_obj('Slade_Face', V, F, [M['skin_flat'], M['lash'], M['brow'], M['black'], None, M['crease']], mat_idx=MI)
    face.data.materials[4] = vent_glow_mat()
    face.shape_key_add(name='Basis', from_mix=False)
    for kname in SHAPE_KEYS:
        kb = face.shape_key_add(name=kname, from_mix=False)
        kv, _, _ = build_face(key_params(kname))
        for i, co in enumerate(kv): kb.data[i].co = co
    # flat shading for brows/lash reads crisper: keep smooth for lids
    pol = face.data.polygons
    pol.foreach_set('use_smooth', [MI[i] in (0, 3) for i in range(len(pol))])

    # ---- eyes ----
    eyes = {}
    for side in 'LR':
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=32, radius=1.0, location=EYE_C[side])
        e = bpy.context.active_object; e.name = 'Slade_Eye_' + side
        e.scale = EYE_RAD
        set_smooth(e)
        # aim empty: rotates with the eye bone; the iris/pupil/highlights are drawn in its space,
        # so the sclera never pokes through the lids when the eyes look around.
        aim = link(bpy.data.objects.new('EyeAim_' + side, None))
        aim.location = EYE_C[side]; aim.scale = EYE_RAD; aim.empty_display_size = 1.0
        e.data.materials.append(eye_mat('M_Eye_' + side, aim))
        eyes[side] = e; eyes['aim' + side] = aim

    # ---- headset ----
    hs = []
    Y0 = 0.10
    # band: rounded-rect profile over the head
    bpath, bups = [], []
    for i in range(65):
        a = math.radians(lerp(0, 180, i / 64))
        p = Vector((1.02 * math.cos(a), Y0, 0.30 + 0.83 * math.sin(a)))
        bpath.append(p); bups.append(Vector((0, -1, 0)))
    band = sweep('Slade_HeadsetBand', bpath, rrect_prof(0.17, 0.075, 0.03, 3), ups=bups, mats=[M['black']])
    hs.append(band)
    bpath2 = [p + (p - Vector((0, Y0, 0.30))).normalized() * 0.040 for p in bpath[6:-6]]
    bandstripe = sweep('Slade_HeadsetBandStripe', bpath2, rrect_prof(0.07, 0.016, 0.006, 2), ups=bups[6:-6], mats=[M['orange']])
    hs.append(bandstripe)
    cup_parts = []
    for s in (1, -1):
        sd = 'L' if s > 0 else 'R'
        cx = 0.86 * s
        # yoke from band end to cup
        yk = sweep('Slade_Yoke_' + sd, [Vector((1.02 * s, Y0, 0.40)), Vector((1.04 * s, Y0, 0.26)), Vector((1.05 * s, Y0, 0.12))],
                   rrect_prof(0.12, 0.05, 0.02, 2), ups=[Vector((0, -1, 0))] * 3, mats=[M['black']])
        hs.append(yk)
        prof = [(0.0, 0.0), (0.24, 0.0), (0.31, 0.02), (0.335, 0.06), (0.335, 0.14), (0.31, 0.19), (0.27, 0.21), (0.0, 0.21)]
        cup = lathe('Slade_Cup_' + sd, prof, 64, [M['black']], sz=1.18)
        face_p = [(0.0, 0.0), (0.215, 0.0), (0.225, 0.012), (0.22, 0.03), (0.0, 0.03)]
        plate = lathe('Slade_CupPlate_' + sd, face_p, 64, [M['orange']], sz=1.18)
        ringp = [(0.235, 0.0), (0.262, 0.0), (0.262, 0.012), (0.235, 0.012)]
        trim = lathe('Slade_CupTrim_' + sd, [(0.330, 0.075), (0.342, 0.08), (0.342, 0.125), (0.330, 0.13)], 64, [M['orange_glow']], sz=1.18)
        ring = lathe('Slade_CupLED_' + sd, [(0.236, -0.004), (0.262, -0.004), (0.264, 0.008), (0.238, 0.008), (0.236, -0.004)], 64, [M['led']], sz=1.18)
        # logo slash on plate
        logo = sweep('Slade_CupLogo_' + sd, [Vector((-0.07, -0.10, 0.032)), Vector((0.07, 0.10, 0.032))],
                     rrect_prof(0.045, 0.012, 0.005, 2), mats=[M['black']])
        for ob, base in ((cup, 0.0), (trim, 0.0), (plate, 0.205), (ring, 0.207), (logo, 0.205)):
            rot = Euler((0, math.radians(90 * s), 0)).to_matrix().to_4x4()
            ob.matrix_world = Matrix.Translation((cx + s * base, 0.06, -0.02)) @ rot
            hs.append(ob)
        cup_parts += [cup, plate, ring, logo, trim]
    for ob in hs:
        outline(ob, M['outline'], 0.010) if ob.name.startswith(('Slade_HeadsetBand', 'Slade_Cup_', 'Slade_Yoke')) and 'Stripe' not in ob.name else None

    # ---- mic boom (character's right = -X) ----
    mpts = [Vector((-1.06, -0.12, -0.10)), Vector((-1.04, -0.40, -0.26)), Vector((-0.86, -0.78, -0.42)),
            Vector((-0.55, -0.98, -0.50)), Vector((-0.34, -1.05, -0.52))]
    mpath = catmull(mpts, 10)
    boom = sweep('Slade_MicBoom', mpath, circle_prof(0.022, 10), mats=[M['black']])
    tip_dir = (mpath[-1] - mpath[-4]).normalized()
    cap = lathe('Slade_MicCapsule', [(0.0, -0.02), (0.035, -0.015), (0.045, 0.02), (0.045, 0.09), (0.035, 0.12), (0.0, 0.125)], 32, [M['orange_glow']])
    q = Vector((0, 0, 1)).rotation_difference(tip_dir)
    cap.matrix_world = Matrix.Translation(mpath[-1] - tip_dir * 0.01) @ q.to_matrix().to_4x4()
    piv = lathe('Slade_MicPivot', [(0.0, 0.0), (0.07, 0.0), (0.075, 0.03), (0.07, 0.06), (0.0, 0.06)], 32, [M['black']])
    piv.matrix_world = Matrix.Translation((-1.09, -0.12, -0.10)) @ Euler((0, math.radians(-90), 0)).to_matrix().to_4x4()
    outline(boom, M['outline'], 0.006)

    # ---- v3 body: athletic V-taper, fitted tactical jacket ----
    neck = lathe('Slade_Neck', [(0.0, -1.60), (0.40, -1.60), (0.37, -1.25), (0.35, -0.90), (0.33, -0.45), (0.0, -0.45)], 48, [M['black']])
    neck.location = (0, 0.12, 0)

    def jacket_mesh():
        # (z, half-width a, half-depth b, y centre, superellipse exponent): broad defined shoulders -> narrow waist
        # v4 fit: strong traps into a thick neck, full chest + shoulders, V-taper to a lean waist
        prof = [(-1.26, 0.44, 0.40, 0.12, 2.0), (-1.40, 0.84, 0.48, 0.12, 2.3), (-1.58, 1.22, 0.58, 0.13, 2.6),
                (-1.82, 1.44, 0.64, 0.14, 2.9), (-2.10, 1.46, 0.68, 0.15, 3.0), (-2.55, 1.32, 0.68, 0.15, 2.9),
                (-3.10, 1.10, 0.59, 0.15, 2.6), (-3.70, 0.98, 0.53, 0.15, 2.4), (-4.40, 1.00, 0.53, 0.15, 2.4)]
        ex = [p[4] for p in prof]
        rows = catmull([Vector((p[0], p[1], p[2], p[3])) for p in prof], 8)
        exs = []
        for i in range(len(rows)):
            t = i / (len(rows) - 1) * (len(prof) - 1); k = min(int(t), len(prof) - 2)
            exs.append(lerp(ex[k], ex[k + 1], t - k))
        NS = 96
        verts, faces = [], []
        for r, e in zip(rows, exs):
            z, a, b, yc = r
            for i in range(NS):
                th = 2 * math.pi * i / NS
                c, s_ = math.cos(th), math.sin(th)
                x = a * math.copysign(abs(c) ** (2 / e), c)
                y = b * math.copysign(abs(s_) ** (2 / e), s_)
                p = Vector((x, yc + y, z))
                if y < 0:
                    # chest planes: slight forward volume over the pecs, flat abdomen
                    pec = math.exp(-(((abs(x) - 0.52) / 0.42) ** 2) - ((z + 2.28) / 0.36) ** 2)
                    p.y -= 0.10 * pec                                            # pecs
                    p.y += 0.035 * math.exp(-((x / 0.07) ** 2) - ((z + 2.35) / 0.45) ** 2)   # sternum groove
                    p.y += 0.03 * math.exp(-(((abs(x) - 0.55) / 0.45) ** 2) - ((z + 2.72) / 0.07) ** 2)  # under-pec line
                    radial = Vector((x, y, 0)).normalized()
                    for (x0, z0, x1, z1, depth, wid) in JACKET_FOLDS:
                        for sg in (1, -1):
                            a0 = Vector((sg * x0, z0)); a1 = Vector((sg * x1, z1)); q = Vector((x, z))
                            t = max(0.0, min(1.0, (q - a0).dot(a1 - a0) / (a1 - a0).length_squared))
                            dist = (q - (a0 + (a1 - a0) * t)).length
                            fall = math.sin(math.pi * t) ** 0.7
                            p -= radial * depth * fall * math.exp(-(dist / wid) ** 2)
                verts.append(p)
        nr = len(rows)
        for j in range(nr - 1):
            for i in range(NS):
                a = j * NS + i; b2 = j * NS + (i + 1) % NS
                faces.append((a, b2, b2 + NS, a + NS))
        ob = mesh_obj('Slade_Jacket', verts, faces, [M['jacket']])
        bm = bmesh.new(); bm.from_mesh(ob.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
        return ob
    jacket = jacket_mesh()
    JBVH = BVHTree.FromObject(jacket, bpy.context.evaluated_depsgraph_get())

    def jproj(x, z, off):
        hit = JBVH.ray_cast(Vector((x, -4, z)), Vector((0, 1, 0)))
        if hit[0] is None: return None, None
        return hit[0] + hit[1] * off, hit[1]

    def jline(name, pts2d, w, h, off, mat, n_per=6):
        path, ups = [], []
        P2 = catmull([Vector((x, 0, z)) for x, z in pts2d], n_per) if len(pts2d) > 2 else [Vector((x, 0, z)) for x, z in pts2d]
        for q in P2:
            loc, nor = jproj(q.x, q.z, off)
            if loc is None: continue
            path.append(loc); ups.append(nor)
        if len(path) < 2: return None
        return sweep(name, path, rrect_prof(w, h, min(w, h) * 0.45, 2), ups=ups, mats=[mat])

    def jprism(name, pts2d, off0, off1, mat):
        """filled 2D polygon (x,z) laid onto the jacket as a thin plate."""
        cx = sum(p[0] for p in pts2d) / len(pts2d); cz = sum(p[1] for p in pts2d) / len(pts2d)
        top = [jproj(x, z, off1)[0] for x, z in pts2d]; bot = [jproj(x, z, off0)[0] for x, z in pts2d]
        ct = jproj(cx, cz, off1)[0]; cb = jproj(cx, cz, off0)[0]
        n = len(pts2d); verts = top + bot + [ct, cb]; faces = []
        for i in range(n):
            j = (i + 1) % n
            faces += [(2 * n, i, j), (2 * n + 1, n + j, n + i), (i, n + i, n + j, j)]
        ob = mesh_obj(name, verts, faces, [mat], smooth_shade=False)
        bm = bmesh.new(); bm.from_mesh(ob.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
        return ob

    def ell(cx, cz, rx, rz, a0=0, a1=360, n=20):
        return [(cx + rx * math.cos(math.radians(lerp(a0, a1, i / n))), cz + rz * math.sin(math.radians(lerp(a0, a1, i / n))))
                for i in range(n if a1 - a0 >= 360 else n + 1)]

    # ---- v3 full arms: upper arm / forearm / gloved hand, rigid parts per bone ----
    ARMP = {1: dict(upper=[], fore=[], hand=[]), -1: dict(upper=[], fore=[], hand=[])}
    glove_mat = toon_mat('M_Glove', '#1D1E25', '#16171D', '#0F1014', rim='#FF7A1A', rim_str=0.55, spec=0.25, spec_size=2.0)
    arms = []
    for sg in (1, -1):
        sd = 'L' if sg > 0 else 'R'
        Sh, El, Wr = JOINTS[sg]['sh'], JOINTS[sg]['el'], JOINTS[sg]['wr']
        du = (El - Sh).normalized()
        apath = [Sh - du * 0.10 + (El + du * 0.06 - (Sh - du * 0.10)) * (i / 29) for i in range(30)]
        rads = []
        for i in range(30):
            t = i / 29
            r = 0.235 + 0.085 * (1 - smooth(t / 0.45)) + 0.045 * math.exp(-((t - 0.52) / 0.17) ** 2) - 0.02 * smooth((t - 0.8) / 0.2)
            r -= 0.012 * math.exp(-((t - 0.76) / 0.03) ** 2)                  # deltoid -> biceps -> elbow
            rads.append((r, r * 0.93))
        arm = sweep('Slade_Arm_' + sd, apath, circle_prof(1.0, 24), ups=[Vector((0, -1, 0))] * 30, scales=rads, mats=[M['jacket']])
        arms.append((arm, apath, rads, sg)); ARMP[sg]['upper'].append(arm)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=0.34, location=Sh)
        ball = bpy.context.active_object; ball.name = 'Slade_Deltoid_' + sd; ball.data.materials.append(M['jacket']); set_smooth(ball)
        ARMP[sg]['upper'].append(ball)
        # forearm
        dfo = (Wr - El).normalized()
        fpath = [El - dfo * 0.02 + (Wr - El + dfo * 0.02) * (i / 19) for i in range(20)]
        frads = []
        for i in range(20):
            t = i / 19; r = lerp(0.235, 0.172, smooth(t)) + 0.035 * math.exp(-((t - 0.25) / 0.2) ** 2)   # forearm muscle
            frads.append((r, r * 0.90))
        fore = sweep('Slade_Forearm_' + sd, fpath, circle_prof(1.0, 24), ups=[Vector((0, -1, 0))] * 20, scales=frads, mats=[M['jacket']])
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=0.24, location=El)
        elb = bpy.context.active_object; elb.name = 'Slade_Elbow_' + sd; elb.data.materials.append(M['jacket']); set_smooth(elb)
        # glove cuff + orange trim ring
        cpath = [Wr - dfo * 0.26 + dfo * (0.30 * i / 7) for i in range(8)]
        cuff = sweep('Slade_Cuff_' + sd, cpath, circle_prof(1.0, 24), ups=[Vector((0, -1, 0))] * 8,
                     scales=[(0.195, 0.180)] * 8, mats=[glove_mat])
        tpath = [Wr - dfo * 0.24 + dfo * (0.04 * i / 3) for i in range(4)]
        ctrim = sweep('Slade_CuffTrim_' + sd, tpath, circle_prof(1.0, 24), ups=[Vector((0, -1, 0))] * 4,
                      scales=[(0.206, 0.190)] * 4, mats=[M['orange_glow']])
        ARMP[sg]['fore'] += [fore, elb, cuff, ctrim]
        # gloved hand with finger-curl shape keys
        hv, hf = hand_geo(sg, HAND_POSES['relaxed'])
        hand = mesh_obj('Slade_Hand_' + sd, hv, hf, [glove_mat])
        bm = bmesh.new(); bm.from_mesh(hand.data); bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(hand.data); bm.free()
        hand.shape_key_add(name='Basis', from_mix=False)
        for kn in ('fist', 'point', 'open'):
            kb = hand.shape_key_add(name=kn, from_mix=False)
            kv, _ = hand_geo(sg, HAND_POSES[kn])
            for i, co in enumerate(kv): kb.data[i].co = co
        ARMP[sg]['hand'].append(hand)
        # orange knuckle trim on the back of the glove
        W0, d0, t0, n0 = hand_frame(sg)
        for boff, _, rad in FINGERS:     # one orange plate per knuckle
            kp = [W0 + (d0 * 0.278 + t0 * (boff + o) - n0 * 0.066) * HS for o in (0.026, 0.0, -0.026)]
            ARMP[sg]['hand'].append(sweep('Slade_KnucklePlate_' + sd, kp, rrect_prof(0.058, 0.026, 0.011, 2), ups=[-n0] * 3, mats=[M['orange_glow']]))
        bp = [W0 + (d0 * a_ - n0 * 0.074) * HS for a_ in (0.08, 0.16, 0.24)]        # back-of-hand plate
        ARMP[sg]['hand'].append(sweep('Slade_HandPlate_' + sd, bp, rrect_prof(0.17, 0.022, 0.03, 3), ups=[-n0] * 3, mats=[M['black']]))

    # ---- khopesh (right hand): black blade, glowing orange edge, scarab pommel ----
    sword = build_khopesh(M, fold_mat_ref=None)
    ARMP[-1]['hand'] += sword

    # high tactical collar with a front notch
    NS = 72; verts, faces = [], []
    def collar_top(az):
        fy = -math.cos(az)
        return -0.98 - 0.16 * (max(0.0, fy) ** 6)
    for j, v in enumerate([0.0, 0.5, 1.0]):
        for i in range(NS):
            az = 2 * math.pi * i / NS
            z = lerp(-1.42, collar_top(az), v)
            r = lerp(0.56, 0.425, v)
            verts.append(Vector((r * math.sin(az), 0.12 - r * math.cos(az), z)))
    for j in range(2):
        for i in range(NS):
            a = j * NS + i; b2 = j * NS + (i + 1) % NS
            faces.append((a, b2, b2 + NS, a + NS))
    collar = mesh_obj('Slade_Collar', verts, faces, [M['jacket']])
    so = collar.modifiers.new('thick', 'SOLIDIFY'); so.thickness = 0.035; so.offset = 1
    bv = collar.modifiers.new('bevel', 'BEVEL'); bv.width = 0.01; bv.segments = 2; bv.limit_method = 'ANGLE'
    apply_mods(collar); set_smooth(collar)
    cpath, cups = [], []
    for i in range(NS):
        az = 2 * math.pi * i / NS
        r = 0.445
        cpath.append(Vector((r * math.sin(az), 0.12 - r * math.cos(az), collar_top(az) + 0.004))); cups.append(Vector((0, 0, 1)))
    collar_pipe = sweep('Slade_CollarPiping', cpath, circle_prof(0.016, 8), closed=True, ups=cups, mats=[M['orange_glow']])

    lapels = []
    pipes = []
    fold_mat = toon_mat('M_FoldLine', '#101016', '#0E0E14', '#0B0B10', rim_str=0.0)
    # harness straps (black, orange centre line) + chest strap with buckle
    for sg in (1, -1):
        sp_ = [(sg * 0.66, -1.48), (sg * 0.76, -1.95), (sg * 0.80, -2.60), (sg * 0.74, -3.30), (sg * 0.70, -4.20)]
        pipes.append(jline('Slade_Strap', sp_, 0.13, 0.022, 0.014, M['black']))
        pipes.append(jline('Slade_Piping_' + ('L' if sg > 0 else 'R'), sp_, 0.024, 0.012, 0.030, M['orange_glow']))
        # side seam piping down the flank (keeps the V read)
        pipes.append(jline('Slade_SidePiping', [(sg * 1.36, -1.95), (sg * 1.20, -2.70), (sg * 1.01, -3.50), (sg * 0.98, -4.30)],
                           0.030, 0.012, 0.006, M['orange_glow']))
        # shoulder seam down the sleeve, below the armour
        arm, apath, rads, _ = [a for a in arms if a[3] == sg][0]
        path, ups = [], []
        for i, (p_, r) in enumerate(zip(apath, rads)):
            if i < 12 or i > 27: continue
            d = Vector((sg * 0.80, -0.60, 0)).normalized()
            path.append(p_ + d * (r[0] + 0.006)); ups.append(d)
        if len(path) > 3:
            ARMP[sg]['upper'].append(sweep('Slade_Seam_' + ('L' if sg > 0 else 'R'), path, rrect_prof(0.028, 0.013, 0.006, 2), ups=ups, mats=[M['orange_glow']]))
    pipes.append(jline('Slade_ChestStrap', [(-0.78, -2.98), (0.0, -3.00), (0.78, -2.98)], 0.10, 0.022, 0.034, M['black'], n_per=10))
    pipes.append(jprism('Slade_Buckle', [(-0.09, -2.93), (0.09, -2.93), (0.09, -3.07), (-0.09, -3.07)], 0.040, 0.066, M['orange']))
    pipes.append(jprism('Slade_BuckleSlot', [(-0.05, -2.97), (0.05, -2.97), (0.05, -3.03), (-0.05, -3.03)], 0.050, 0.070, M['black']))
    # anime fold strokes
    for (x0, z0, x1, z1, depth, wid) in JACKET_FOLDS:
        for s2 in (1, -1):
            path, ups, scs = [], [], []
            for i in range(16):
                t = 0.12 + 0.7 * i / 15
                loc, nor = jproj(s2 * lerp(x0, x1, t), lerp(z0, z1, t), 0.004)
                if loc is None: continue
                path.append(loc); ups.append(nor); scs.append((0.011 * math.sin(math.pi * (i / 15)) ** 0.8 + 0.001, 0.004))
            if len(path) > 3:
                pipes.append(sweep('Slade_Fold', path, rrect_prof(1.0, 1.0, 0.3, 1), ups=ups, scales=scs, mats=[fold_mat]))
    for arm, apath, rads, sg in arms:
        for tt in (0.55, 0.68):
            k = int(tt * (len(apath) - 1)); p_ = apath[k]; r = rads[k][0]
            path = []; scs = []
            for i in range(12):
                a = math.radians(lerp(-140, -40, i / 11))
                d = Vector((math.cos(a) * sg, math.sin(a), 0))
                path.append(p_ + d * (r + 0.004) + Vector((0, 0, 0.05 * (i / 11 - 0.5) * sg))); scs.append((0.010 * math.sin(math.pi * i / 11) + 0.001, 0.004))
            ARMP[sg]['upper'].append(sweep('Slade_SleeveFold', path, rrect_prof(1.0, 1.0, 0.3, 1), scales=scs, mats=[fold_mat]))
    # zipper (centre) + puller
    zipper = jline('Slade_Zipper', [(0.0, -1.42), (0.0, -2.6), (0.0, -4.3)], 0.028, 0.013, 0.006, M['black'])
    zp, zn = jproj(0.0, -1.58, 0.02)
    puller = sweep('Slade_ZipPull', [zp, zp + Vector((0, -0.02, -0.11))], rrect_prof(0.035, 0.014, 0.006, 2), mats=[M['orange']])

    # small scarab emblem (Khepri with sun disc) on the left chest
    SX, SZ, SS = 0.40, -2.22, 1.10
    def sc2(pts): return [(SX + x * SS, SZ + z * SS) for x, z in pts]
    emblem = []
    emblem.append(jprism('Slade_Scarab', sc2(ell(0, -0.025, 0.062, 0.080, n=22)), 0.016, 0.034, M['orange']))
    emblem.append(jprism('Slade_ScarabHead', sc2(ell(0, 0.068, 0.040, 0.026, 0, 180, 10) + [(-0.040, 0.058), (0.040, 0.058)][::-1]), 0.016, 0.032, M['orange']))
    ln = jline('Slade_ScarabSplit', sc2([(0, 0.050), (0, -0.095)]), 0.008, 0.006, 0.036, fold_mat); emblem.append(ln)
    ln = jline('Slade_ScarabSplit', sc2([(-0.058, 0.010), (0.058, 0.010)]), 0.007, 0.006, 0.036, fold_mat); emblem.append(ln)
    for sg in (1, -1):
        emblem.append(jline('Slade_ScarabWing', sc2([(sg * 0.060, 0.035), (sg * 0.110, 0.070), (sg * 0.155, 0.060), (sg * 0.175, 0.020)]), 0.012, 0.008, 0.020, M['gold'], 5))
        emblem.append(jline('Slade_ScarabWing', sc2([(sg * 0.062, -0.010), (sg * 0.105, 0.005), (sg * 0.140, -0.030)]), 0.010, 0.008, 0.020, M['gold'], 5))
        emblem.append(jline('Slade_ScarabLeg', sc2([(sg * 0.050, -0.080), (sg * 0.085, -0.120)]), 0.008, 0.006, 0.020, M['gold']))
    sun_pts = ell(0, 0.135, 0.036, 0.036, n=18)
    emblem.append(jline('Slade_ScarabSun', sc2(sun_pts + sun_pts[:3]), 0.010, 0.008, 0.020, M['gold'], 3))
    pipes += [e for e in emblem if e is not None]

    # shoulder armour: a cap plate + one lower lame per side, with orange-gold glyph-band lines
    plates, glyphs = [], []
    def cap_frame(sg):
        C = JOINTS[sg]['sh'] + Vector((0, 0, 0.03)); R = 0.39
        n0 = Vector((sg * 0.50, 0.0, 0.87)).normalized(); e1 = Vector((0, -1, 0))
        e2 = n0.cross(e1).normalized(); e1 = e2.cross(n0).normalized()
        return C, R, n0, e1, e2
    def cap_pt(fr, al, be, off=0.0, rs=1.0):
        C, R, n0, e1, e2 = fr
        al, be = math.radians(al), math.radians(be)
        d = n0 * math.cos(al) + (e1 * math.cos(be) + e2 * math.sin(be)) * math.sin(al)
        return C + d * (R * rs + off), d
    def shell(name, fr, a0, a1, b0, b1, rs, thick, mat, nu=28, nv=10):
        verts, faces = [], []
        for lay in (thick, 0.0):
            for j in range(nv + 1):
                for i in range(nu + 1):
                    p_, d = cap_pt(fr, lerp(a0, a1, j / nv), lerp(b0, b1, i / nu), lay, rs)
                    verts.append(p_)
        W = nu + 1; layer = W * (nv + 1)
        for j in range(nv):
            for i in range(nu):
                a = j * W + i
                faces.append((a, a + 1, a + W + 1, a + W)); b = layer + a
                faces.append((b + W, b + W + 1, b + 1, b))
        border = [(0, i) for i in range(nu)] + [(j, nu) for j in range(nv)] + [(nv, nu - i) for i in range(nu)] + [(nv - j, 0) for j in range(nv)]
        for k in range(len(border)):
            j0, i0 = border[k]; j1, i1 = border[(k + 1) % len(border)]
            a = j0 * W + i0; b = j1 * W + i1
            faces.append((b, a, layer + a, layer + b))
        ob = mesh_obj(name, verts, faces, [mat])
        bm = bmesh.new(); bm.from_mesh(ob.data); bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces); bm.to_mesh(ob.data); bm.free()
        bv = ob.modifiers.new('bevel', 'BEVEL'); bv.width = 0.008; bv.segments = 2; bv.limit_method = 'ANGLE'
        apply_mods(ob); set_smooth(ob)
        return ob
    def cap_line(fr, pts, rs, w=0.020):
        path, ups = [], []
        for al, be in pts:
            p_, d = cap_pt(fr, al, be, 0.0, rs); path.append(p_); ups.append(d)
        return sweep('Slade_Glyph', path, rrect_prof(w, 0.010, 0.004, 2), ups=ups, mats=[M['gold']])
    for sg in (1, -1):
        fr = cap_frame(sg); sd = 'L' if sg > 0 else 'R'
        plates.append(shell('Slade_ShoulderPlate_' + sd, fr, 0, 60, -130, 130, 1.0, 0.035, M['black']))
        plates.append(shell('Slade_ShoulderLame_' + sd, fr, 57, 80, -120, 120, 0.97, 0.030, M['black'], nv=6))
        top = 1.0 + 0.035 + 0.004
        # usekh-collar style bands: two rings + vertical ticks between, a zigzag on the lame, an angled lead line
        for al in (24, 46):
            glyphs.append(cap_line(fr, [(al, b) for b in range(-115, 116, 5)], top))
        for b in range(-100, 101, 10):
            glyphs.append(cap_line(fr, [(27, b), (35, b), (43, b)], top, 0.016))
        for b in range(-95, 96, 20):
            glyphs.append(cap_line(fr, [(50, b - 5), (55, b), (50, b + 5)], top, 0.014))
        zz = []
        for i, b in enumerate(range(-105, 106, 7)):
            zz.append((64 if i % 2 == 0 else 74, b))
        glyphs.append(cap_line(fr, zz, 0.97 + 0.030 + 0.004, 0.015))
        glyphs.append(cap_line(fr, [(8, b) for b in range(-180, 181, 12)], top, 0.016))   # top roundel
    glyphs = [g for g in glyphs if g is not None]

    # ---- cable (character's left, behind the cup down to the collar) ----
    cpts = [Vector((0.92, 0.22, -0.30)), Vector((0.85, 0.36, -0.60)), Vector((0.64, 0.44, -0.88)), Vector((0.38, 0.42, -1.04))]
    cab_path = catmull(cpts, 12)
    cable = sweep('Slade_Cable', cab_path, circle_prof(0.022, 8), mats=[M['black']])

    # ---- outlines ----
    for ob, t in [(a[0], 0.022) for a in arms] + [(o, 0.020) for sg in (1, -1) for o in ARMP[sg]['fore'] if 'Trim' not in o.name] + [(ARMP[sg]['hand'][0], 0.010) for sg in (1, -1)] + [(ARMP[sg]['upper'][1], 0.020) for sg in (1, -1)] + [(helm, 0.018), (mask, 0.010), (rim, 0.006), (crest, 0.006), (fin, 0.008), (jacket, 0.024),
                  (collar, 0.016), (neck, 0.014), (cable, 0.006), (piv, 0.006)] + [(sword[0], 0.010)] + [(pl, 0.008) for pl in plates] + [(st, 0.004) for st in stripes] + [(c, 0.008) for c in cup_parts if c.name.startswith('Slade_Cup_')] + [(c, 0.005) for c in cheeks] + [(lp, 0.006) for lp in lapels]:
        if 'Outline' not in [m.name for m in ob.modifiers] and not (ob.name.startswith('Slade_Cup_') and any(md.name == 'Outline' for md in ob.modifiers)):
            outline(ob, M['outline'], t)
    # face mesh outline (thin, lids/brows/vent get crisp edges)

    for h in (helper, helper_mask):
        bpy.data.objects.remove(h)

    # ================================================= ARMATURE
    arm_d = bpy.data.armatures.new('Slade_Rig')
    arm = link(bpy.data.objects.new('Slade_Rig', arm_d))
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode='EDIT')
    eb = arm_d.edit_bones
    def bone(name, h, t, parent=None, roll=0.0):
        b = eb.new(name); b.head = h; b.tail = t; b.roll = roll
        if parent: b.parent = eb[parent]; b.use_connect = False
        return b
    bone('root', (0, 0, -4.4), (0, 0, -3.4))
    bone('spine', (0, 0.12, -3.4), (0, 0.12, -1.45), 'root')
    bone('neck', (0, 0.12, -1.45), (0, 0.08, -0.55), 'spine')
    bone('head', (0, 0.08, -0.55), (0, 0.08, 0.95), 'neck')
    for side in 'LR':
        c = EYE_C[side]
        bone('eye_' + side, tuple(c), tuple(c + Vector((0, 0, 0.2))), 'head')   # upright like the others
    bone('mic', (-1.06, -0.12, -0.10), (-0.34, -1.05, -0.52), 'head')
    cab_pts = [cab_path[int(round(i * (len(cab_path) - 1) / 3))] for i in range(4)]
    for i in range(3):
        bone('cable_%d' % (i + 1), tuple(cab_pts[i]), tuple(cab_pts[i + 1]), 'head' if i == 0 else 'cable_%d' % i)
    for sg, sd in ((1, 'L'), (-1, 'R')):
        J = JOINTS[sg]
        bone('upper_arm_' + sd, tuple(J['sh']), tuple(J['el']), 'spine')
        bone('forearm_' + sd, tuple(J['el']), tuple(J['wr']), 'upper_arm_' + sd)
        bone('hand_' + sd, tuple(J['wr']), tuple(J['tip']), 'forearm_' + sd)
    bpy.ops.object.mode_set(mode='OBJECT')

    def parent_bone(ob, bname):
        mw = ob.matrix_world.copy()
        ob.parent = arm; ob.parent_type = 'BONE'; ob.parent_bone = bname
        bpy.context.view_layer.update()
        ob.matrix_world = mw

    head_objs = [skin, helm, mask, rim, crest, fin, fin_edge, face] + cheeks + stripes + hs + [piv]
    for ob in head_objs: parent_bone(ob, 'head')
    for ob in (boom, cap): parent_bone(ob, 'mic')
    for side in 'LR':
        parent_bone(eyes[side], 'head'); parent_bone(eyes['aim' + side], 'eye_' + side)
    parent_bone(neck, 'neck')
    for ob in [jacket, collar, collar_pipe, zipper, puller] + lapels + pipes: parent_bone(ob, 'spine')
    for ob in plates + glyphs:
        xs = sum(v.co.x for v in ob.data.vertices) / max(1, len(ob.data.vertices))
        ARMP[1 if xs > 0 else -1]['upper'].append(ob)
    for sg, sd in ((1, 'L'), (-1, 'R')):
        for part, bn in (('upper', 'upper_arm_'), ('fore', 'forearm_'), ('hand', 'hand_')):
            for ob in ARMP[sg][part]: parent_bone(ob, bn + sd)
    # cable: skinned to cable_1..3
    for i in range(3): cable.vertex_groups.new(name='cable_%d' % (i + 1))
    ring_n = 8; nring = len(cab_path)
    for vi, v in enumerate(cable.data.vertices):
        r = min(vi // ring_n, nring - 1) if vi < nring * ring_n else (0 if vi == nring * ring_n else nring - 1)
        t = r / (nring - 1) * 3
        for i in range(3):
            w = max(0.0, 1 - abs(t - (i + 0.5)) / 1.0)
            if w > 0: cable.vertex_groups[i].add([vi], w, 'REPLACE')
    am = cable.modifiers.new('Armature', 'ARMATURE'); am.object = arm
    cable.modifiers.move(len(cable.modifiers) - 1, 0)
    cable.parent = arm

    for o in sc.objects:
        if o.type == 'MESH' and o.name.startswith('Slade_'):
            o['slade_part'] = True

    # ================================================= LIGHTS / WORLD / CAMERA
    def sun(name, rot, energy, col):
        l = bpy.data.lights.new(name, 'SUN'); l.energy = energy; l.color = col
        l.use_shadow = False
        try: l.angle = math.radians(8)
        except Exception: pass
        o = link(bpy.data.objects.new(name, l)); o.rotation_euler = [math.radians(a) for a in rot]
        return o
    sun('Key_TopLeft', (52, 0, -32), 2.6, (1.0, 0.97, 0.93))       # from top-left-front
    sun('Fill_Right', (75, 0, 48), 0.9, (0.86, 0.90, 1.0))         # soft right fill
    sun('Rim_Orange', (60, 0, 150), 3.8, (1.0, 0.48, 0.10))
    sun('Rim_Orange_L', (62, 0, -150), 2.4, (1.0, 0.48, 0.10))        # back-right orange rim
    world = bpy.data.worlds.new('World') if not bpy.data.worlds else bpy.data.worlds[0]
    sc.world = world
    try: world.use_nodes = True
    except Exception: pass
    bg = world.node_tree.nodes.get('Background')
    if bg: bg.inputs['Color'].default_value = (0.42, 0.40, 0.44, 1); bg.inputs['Strength'].default_value = 0.45

    cam_d = bpy.data.cameras.new('Cam_Bust'); cam_d.lens = 85
    cam = link(bpy.data.objects.new('Cam_Bust', cam_d))
    cam.location = (-0.55, -17.6, -1.25); cam.rotation_euler = (math.radians(90), 0, 0)
    sc.camera = cam
    camh_d = bpy.data.cameras.new('Cam_Face'); camh_d.lens = 85
    camh = link(bpy.data.objects.new('Cam_Face', camh_d))
    camh.location = (0, -6.0, -0.02); camh.rotation_euler = (math.radians(90), 0, 0)

    # ================================================= RENDER SETTINGS
    r = sc.render
    r.engine = 'BLENDER_EEVEE'
    r.resolution_x = r.resolution_y = 1080; r.resolution_percentage = 100
    r.film_transparent = True
    r.image_settings.file_format = 'PNG'; r.image_settings.color_mode = 'RGBA'
    sc.eevee.taa_render_samples = 16
    try: sc.eevee.use_shadows = False
    except Exception: pass
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    # compositor bloom on the orange glow
    try:
        g = bpy.data.node_groups.new('SladeComp', 'CompositorNodeTree')
        gi = g.nodes.new('CompositorNodeRLayers')
        out = g.nodes.new('NodeGroupOutput')
        g.interface.new_socket('Image', in_out='OUTPUT', socket_type='NodeSocketColor')
        gl = g.nodes.new('CompositorNodeGlare')
        gl.inputs['Type'].default_value = 'Bloom'
        gl.inputs['Threshold'].default_value = 1.05
        gl.inputs['Strength'].default_value = 0.55
        gl.inputs['Size'].default_value = 0.45
        g.links.new(gi.outputs['Image'], gl.inputs['Image'])
        # glow keeps its alpha outside the silhouette: alpha = max(alpha, max(R,G,B) of the bloomed image)
        sep = g.nodes.new('CompositorNodeSeparateColor'); g.links.new(gl.outputs['Image'], sep.inputs[0])
        m1 = g.nodes.new('ShaderNodeMath'); m1.operation = 'MAXIMUM'; g.links.new(sep.outputs['Red'], m1.inputs[0]); g.links.new(sep.outputs['Green'], m1.inputs[1])
        m2 = g.nodes.new('ShaderNodeMath'); m2.operation = 'MAXIMUM'; g.links.new(m1.outputs[0], m2.inputs[0]); g.links.new(sep.outputs['Blue'], m2.inputs[1])
        m3 = g.nodes.new('ShaderNodeMath'); m3.operation = 'MAXIMUM'; m3.use_clamp = True
        g.links.new(m2.outputs[0], m3.inputs[0]); g.links.new(gi.outputs['Alpha'], m3.inputs[1])
        sa = g.nodes.new('CompositorNodeSetAlpha'); sa.inputs['Type'].default_value = 'Replace Alpha'
        g.links.new(gl.outputs['Image'], sa.inputs['Image']); g.links.new(m3.outputs[0], sa.inputs['Alpha'])
        g.links.new(sa.outputs['Image'], out.inputs[0])
        sc.compositing_node_group = g
        r.use_compositing = True
    except Exception as e:
        print('compositor skipped:', e)

    with open(os.path.join(HERE, 'expressions.json'), 'w') as f:
        json.dump({'shape_key_object': 'Slade_Face', 'armature': 'Slade_Rig',
                   'note': 'keys: shape key values 0..1. head: [pitch(+up), yaw(+char left), roll] degrees -> head bone rotation_euler = (-pitch, yaw, roll). eyes: [yaw, pitch(+up)] -> eye_L/eye_R rotation_euler = (-pitch, yaw, 0). All deform bones are upright: X=pitch, Y=yaw, Z=roll.',
                   'expressions': EXPRESSIONS}, f, indent=2)
    sc['slade_expressions'] = json.dumps(EXPRESSIONS)
    POSES.update(solve_poses(arm))
    with open(os.path.join(HERE, 'poses.json'), 'w') as f:
        json.dump({'armature': 'Slade_Rig', 'hand_objects': ['Slade_Hand_L', 'Slade_Hand_R'], 'hand_keys': ['fist', 'point', 'open'],
                   'note': 'bones: local pose rotation per arm bone; blend quat (nlerp) or euler (XYZ, degrees). keys: hand shape keys 0..1. '
                           'SCREEN left = character right (-X). point_* = khopesh tip toward that screen area; finger_point_* = empty left hand.',
                   'poses': POSES}, f, indent=1)
    sc['slade_poses'] = json.dumps(POSES)
    apply_pose('idle')
    bpy.ops.wm.save_as_mainfile(filepath=OUT_BLEND)
    print('saved', OUT_BLEND)
    return arm, face

# ================================================================= ARM POSES
# Directions are armature space (character faces -Y, +X = character's left = SCREEN RIGHT).
# per side: up = upper-arm dir, fo = forearm dir, hand = {'blade': sword dir} (right) or {'d': fingers, 'n': palm normal}
V3 = lambda x, y, z: Vector((x, y, z)).normalized()
POSE_SPECS = {
    'idle': dict(R=dict(up=V3(-0.18, -0.25, -1), fo=V3(0.25, -0.92, -0.05), hand=dict(blade=V3(0.30, -0.45, 0.85), d=V3(1, -0.1, -0.3))),
                 L=dict(up=V3(0.16, -0.12, -1), fo=V3(-0.02, -0.82, -0.58), hand=dict(d=V3(-0.05, -0.75, -0.65), n=V3(-0.9, 0.1, 0.3))),
                 keys=dict(R=dict(fist=1.0), L=dict())),
    'point_left': dict(R=dict(up=V3(-0.45, -0.70, -0.55), fo=V3(-0.25, -0.72, 0.62), hand=dict(blade=V3(-0.50, -0.30, 0.82), d=V3(-0.2, 0.3, -1))),
                       L=dict(up=V3(0.16, -0.12, -1), fo=V3(-0.02, -0.82, -0.58), hand=dict(d=V3(-0.05, -0.75, -0.65), n=V3(-0.9, 0.1, 0.3))),
                       keys=dict(R=dict(fist=1.0), L=dict())),
    'point_right': dict(R=dict(up=V3(0.05, -0.88, -0.45), fo=V3(0.85, -0.45, 0.30), hand=dict(blade=V3(0.92, -0.20, 0.36), d=V3(0, 0.3, -1))),
                        L=dict(up=V3(0.22, 0.05, -1), fo=V3(0.10, -0.45, -0.88), hand=dict(d=V3(0.05, -0.4, -0.9), n=V3(-0.9, 0.1, 0.2))),
                        keys=dict(R=dict(fist=1.0), L=dict())),
    'point_up': dict(R=dict(up=V3(-0.55, -0.45, 0.65), fo=V3(0.05, -0.45, 0.90), hand=dict(blade=V3(0.38, -0.30, 0.88), d=V3(1, -0.1, 0))),
                     L=dict(up=V3(0.16, -0.12, -1), fo=V3(-0.02, -0.82, -0.58), hand=dict(d=V3(-0.05, -0.75, -0.65), n=V3(-0.9, 0.1, 0.3))),
                     keys=dict(R=dict(fist=1.0), L=dict())),
    'finger_point_left': dict(R=dict(up=V3(-0.20, 0.10, -1), fo=V3(-0.12, -0.45, -0.88), hand=dict(blade=V3(0.30, -0.45, 0.85), d=V3(1, -0.1, -0.3))),
                              L=dict(up=V3(0.05, -0.95, -0.28), fo=V3(-0.88, -0.42, 0.20), hand=dict(d=V3(-1, -0.25, 0.12), n=V3(0, 0.15, -1))),
                              keys=dict(R=dict(fist=1.0), L=dict(point=1.0))),
    'finger_point_right': dict(R=dict(up=V3(-0.18, -0.25, -1), fo=V3(0.25, -0.92, -0.05), hand=dict(blade=V3(0.30, -0.45, 0.85), d=V3(1, -0.1, -0.3))),
                               L=dict(up=V3(0.88, -0.45, -0.05), fo=V3(0.82, -0.52, 0.22), hand=dict(d=V3(1, -0.30, 0.15), n=V3(0, 0.1, -1))),
                               keys=dict(R=dict(fist=1.0), L=dict(point=1.0))),
    'finger_point_cam': dict(R=dict(up=V3(-0.18, -0.25, -1), fo=V3(0.25, -0.92, -0.05), hand=dict(blade=V3(0.30, -0.45, 0.85), d=V3(1, -0.1, -0.3))),
                             L=dict(up=V3(0.45, -0.75, -0.50), fo=V3(-0.10, -0.95, 0.30), hand=dict(d=V3(-0.08, -1, 0.05), n=V3(0, 0, -1))),
                             keys=dict(R=dict(fist=1.0), L=dict(point=1.0))),
    'present': dict(R=dict(up=V3(-0.18, -0.25, -1), fo=V3(0.25, -0.92, -0.05), hand=dict(blade=V3(0.30, -0.45, 0.85), d=V3(1, -0.1, -0.3))),
                    L=dict(up=V3(0.30, -0.65, -0.70), fo=V3(0.30, -0.95, 0.10), hand=dict(d=V3(0.35, -0.92, 0.15), n=V3(0, 0.1, 1))),
                    keys=dict(R=dict(fist=1.0), L=dict(open=1.0))),
    'hype': dict(R=dict(up=V3(-0.50, -0.25, 0.83), fo=V3(0.0, -0.25, 0.97), hand=dict(blade=V3(0.40, -0.12, 0.91), d=V3(1, -0.1, 0))),
                 L=dict(up=V3(0.55, -0.55, 0.10), fo=V3(0.10, -0.45, 0.90), hand=dict(d=V3(0.05, -0.2, 1), n=V3(-0.9, 0.2, 0))),
                 keys=dict(R=dict(fist=1.0), L=dict(fist=1.0))),
}
ARM_BONES = [b + s for s in ('L', 'R') for b in ('upper_arm_', 'forearm_', 'hand_')]

def solve_poses(arm):
    out = {}
    B = arm.data.bones
    def rest(n): return B[n].matrix_local.to_3x3()
    for pname, spec in POSE_SPECS.items():
        bones = {}
        for sg, sd in ((1, 'L'), (-1, 'R')):
            sp = spec[sd]
            Ru0 = rest('upper_arm_' + sd); Rf0 = rest('forearm_' + sd); Rh0 = rest('hand_' + sd)
            yu = Ru0.col[1]; R_u = yu.rotation_difference(sp['up']).to_matrix()
            L_u = Ru0.inverted() @ R_u @ Ru0
            yf = R_u @ Rf0.col[1]; R_f = yf.rotation_difference(sp['fo']).to_matrix() @ R_u
            L_f = Rf0.inverted() @ R_u.inverted() @ R_f @ Rf0
            W, d0, t0, n0 = hand_frame(sg)
            h = sp['hand']
            if 'blade' in h:
                t = h['blade']; fb = h['d'] if 'd' in h else sp['fo'] + V3(0, -0.6, -0.6)
                d = (fb - t * fb.dot(t)).normalized()
                n = t.cross(d) if sg < 0 else d.cross(t)
            else:
                d = h['d']; n = (h['n'] - d * h['n'].dot(d)).normalized()
                t = n.cross(d) if sg > 0 else d.cross(n)
            A = Matrix((d0, t0, n0)).transposed(); Bm = Matrix((d, t.normalized(), n.normalized())).transposed()
            R_h = Bm @ A.transposed()
            L_h = Rh0.inverted() @ R_f.inverted() @ R_h @ Rh0
            for bn, L in (('upper_arm_', L_u), ('forearm_', L_f), ('hand_', L_h)):
                q = L.to_quaternion().normalized()
                bones[bn + sd] = dict(quat=[round(c, 5) for c in q], euler=[round(math.degrees(a), 3) for a in q.to_euler('XYZ')])
        out[pname] = dict(bones=bones, keys={'Slade_Hand_L': spec['keys']['L'], 'Slade_Hand_R': spec['keys']['R']})
    return out

POSES = {}

def apply_pose(name):
    arm = bpy.data.objects['Slade_Rig']
    P = POSES[name]
    for bn, v in P['bones'].items():
        pb = arm.pose.bones[bn]; pb.rotation_mode = 'QUATERNION'; pb.rotation_quaternion = v['quat']
    for on, keys in P['keys'].items():
        kb = bpy.data.objects[on].data.shape_keys.key_blocks
        for k in ('fist', 'point', 'open'): kb[k].value = keys.get(k, 0.0)
    bpy.context.view_layer.update()

# ================================================================= POSING
def reset_pose():
    arm = bpy.data.objects['Slade_Rig']; face = bpy.data.objects['Slade_Face']
    for pb in arm.pose.bones:
        pb.rotation_mode = 'XYZ'; pb.rotation_euler = (0, 0, 0); pb.location = (0, 0, 0)
    for kb in face.data.shape_keys.key_blocks[1:]: kb.value = 0.0
    if POSES: apply_pose('idle')

def apply_expression(name, mouth=None, turn=0.0, pose=None):
    reset_pose()
    if pose: apply_pose(pose)
    arm = bpy.data.objects['Slade_Rig']; face = bpy.data.objects['Slade_Face']
    ex = EXPRESSIONS[name]
    for k, v in ex['keys'].items(): face.data.shape_keys.key_blocks[k].value = v
    if mouth:
        for k in MOUTHS: face.data.shape_keys.key_blocks[k].value = 0.0
        face.data.shape_keys.key_blocks[mouth].value = 1.0
    p, y, r = ex['head']
    # head bone points +Z: local X = pitch, local Y = roll (along bone), local Z = yaw
    # upright bones: local X = pitch (+ = nod down), local Y = yaw (+ = turn to character's left), local Z = roll
    hb = arm.pose.bones['head']; hb.rotation_euler = (math.radians(-p), math.radians(y), math.radians(r))
    ey, ep = ex['eyes']
    for s in 'LR':
        eb = arm.pose.bones['eye_' + s]
        eb.rotation_euler = (math.radians(-ep), math.radians(ey), 0)
    if turn:
        arm.pose.bones['root'].rotation_euler = (0, math.radians(turn * 0.75), 0)
        hb.rotation_euler.y += math.radians(turn * 0.25)
    bpy.context.view_layer.update()

def render_to(path, cam='Cam_Bust', res=1080, samples=16):
    sc = bpy.context.scene
    sc.camera = bpy.data.objects[cam]
    sc.render.resolution_x = sc.render.resolution_y = res
    sc.eevee.taa_render_samples = samples
    sc.render.filepath = path
    t = time.time(); bpy.ops.render.render(write_still=True); dt = time.time() - t
    print('rendered', path, '%.1fs' % dt)
    return dt

def make_sheet(cells, tmp):
    from PIL import Image, ImageDraw, ImageFont
    cw, ch, lab = 480, 480, 44
    cols = 4; rows = (len(cells) + cols - 1) // cols
    W = Image.new('RGBA', (cols * cw, rows * (ch + lab)), (0, 0, 0, 0))
    d = ImageDraw.Draw(W)
    try: font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 26)
    except Exception: font = ImageFont.load_default()
    for i, (e, m) in enumerate(cells):
        x, y = (i % cols) * cw, (i // cols) * (ch + lab)
        d.rounded_rectangle((x + 6, y + 6, x + cw - 6, y + ch + lab - 6), 18, fill=(36, 34, 44, 255) if m is None else (30, 40, 48, 255) if m.startswith('pose:') else (48, 36, 30, 255))
        im = Image.open(os.path.join(tmp, '%02d.png' % i)).convert('RGBA')
        W.alpha_composite(im, (x, y + lab - 6))
        txt = e if m is None else m.replace('pose:', '')
        tw = d.textlength(txt, font=font)
        d.text((x + (cw - tw) / 2, y + 12), txt, fill=(255, 140, 40, 255), font=font)
    W.save(os.path.join(DOCS, 'slade3d_v5_sheet.png'))
    print('sheet saved')

if __name__ == '__main__':
    build()
    if '--render' in ARGS or '--preview' in ARGS:
        os.makedirs(DOCS, exist_ok=True)
        tmp = '/tmp/slade_cells'; os.makedirs(tmp, exist_ok=True)
        res = 540 if '--preview' in ARGS else 1080
        apply_expression('neutral', turn=-8, pose='point_left')
        hc = bpy.data.objects['Cam_Bust']; hc.location.x -= 0.45
        dt = render_to(os.path.join(DOCS, 'slade3d_v5_hero.png') if res == 1080 else '/tmp/hero_prev.png', res=res)
        hc.location.x += 0.45
        with open('/tmp/slade_render_time.txt', 'w') as f: f.write('%.1f' % dt)
        if '--face' in ARGS:
            for e in ARGS[ARGS.index('--face')+1].split(','):
                e, _, po = e.partition(':')
                apply_expression(e, pose=po or None)
                render_to('/tmp/face_%s%s.png' % (e, po), cam=os.environ.get('FCAM', 'Cam_Face'), res=int(os.environ.get('FRES', 540)), samples=8)
        if '--sheet' in ARGS:
            cells = [(e, None) for e in EXPRESSIONS] + [('neutral', m) for m in MOUTHS]
            pose_face = dict(hype='hype', present='happy', point_up='smug', finger_point_left='neutral', finger_point_right='neutral')
            cells += [(pose_face.get(p_, 'neutral'), 'pose:' + p_) for p_ in ['idle', 'point_left', 'point_right', 'point_up',
                                                                              'finger_point_left', 'finger_point_right', 'present', 'hype']]
            for i, (e, m) in enumerate(cells):
                if m and m.startswith('pose:'):
                    apply_expression(e, pose=m[5:])
                    render_to(os.path.join(tmp, '%02d.png' % i), cam='Cam_Bust', res=480, samples=12)
                else:
                    apply_expression(e, mouth=m)
                    render_to(os.path.join(tmp, '%02d.png' % i), cam='Cam_Face', res=480, samples=12)
            make_sheet(cells, tmp)
        reset_pose()
        sc = bpy.context.scene; sc.camera = bpy.data.objects['Cam_Bust']
        sc.render.resolution_x = sc.render.resolution_y = 1080; sc.eevee.taa_render_samples = 16
        bpy.ops.wm.save_as_mainfile(filepath=OUT_BLEND)
