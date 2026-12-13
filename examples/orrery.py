"""Brass & Eclipse. A four-second mechanical loop, with no external assets.

    ./render-farm run examples/orrery.py --mode local --frame 1 --out proof

The farm calls this file once per Blender process, then sets each requested
frame. Every pose is a function of frame number, so it renders out of order.
"""
import math
import os

import bpy
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.samples = 12
sc.cycles.max_bounces = 4
sc.render.resolution_x, sc.render.resolution_y = 960, 720
sc.render.resolution_percentage = 100
sc.render.fps = 24
sc.frame_start, sc.frame_end = 1, 96
sc.world = bpy.data.worlds.new("Twilight")
sc.world.color = (0.055, 0.075, 0.12)
sc.view_settings.look = "AgX - Medium High Contrast"


def material(name, rgb, metal=0, rough=.32, glow=0):
    mat = bpy.data.materials.new(name)
    if not mat.node_tree:
        mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*rgb, 1)
    shader.inputs["Metallic"].default_value = metal
    shader.inputs["Roughness"].default_value = rough
    shader.inputs["Emission Color"].default_value = (*rgb, 1)
    shader.inputs["Emission Strength"].default_value = glow
    return mat


gold = material("Champagne brass", (.86, .47, .16), .87, .23)
teal = material("Petrol enamel", (.009, .18, .19), .47, .20)
dark = material("Lacquer", (.008, .026, .047), .42, .24)
ivory = material("Porcelain", (.99, .82, .58), .1)
sun = material("Tangerine", (1, .105, .012), .13, .22, 1.15)
back = material("Velvet", (.006, .021, .04), 0, .84)


def mount(name, z=0, parent=None, tilt=0):
    obj = bpy.data.objects.new(name, None)
    sc.collection.objects.link(obj)
    obj.parent = parent
    obj.location.z = z
    obj.rotation_euler.x = math.radians(tilt)
    return obj


def finish(mat, parent):
    obj = bpy.context.object
    obj.parent = parent
    obj.data.materials.append(mat)
    for face in obj.data.polygons:
        face.use_smooth = True
    return obj


def sphere(r, loc, mat, parent=None):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=r, segments=48, ring_count=32, location=loc)
    return finish(mat, parent)


def rim(r, tube, z, mat, parent=None):
    bpy.ops.mesh.primitive_torus_add(major_radius=r, minor_radius=tube, major_segments=128,
                                    minor_segments=12, location=(0, 0, z))
    return finish(mat, parent)


def drum(r, depth, z, mat, parent=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=128, radius=r, depth=depth, location=(0, 0, z))
    obj = finish(mat, parent)
    edge = obj.modifiers.new("Turned edge", "BEVEL")
    edge.width = min(.045, depth / 4)
    edge.segments = 4
    obj.modifiers.new("Polished", "WEIGHTED_NORMAL")
    return obj


def spin(obj, turns, phase=0):
    # A full revolution in 96 frames, including the last-to-first interval.
    driver = obj.driver_add("rotation_euler", 2).driver
    driver.expression = f"{math.tau * turns / 96:.12f} * (frame - 1) + {phase}"


bpy.ops.mesh.primitive_plane_add(size=200)
finish(back, None)
for radius, depth, z, mat in (
    (1.42, .14, .08, dark), (1.39, .05, .165, gold), (1.29, .21, .29, teal),
    (1.30, .045, .41, gold), (1.21, .08, .46, dark), (.68, .10, .54, gold),
    (.57, .15, .635, teal), (.41, .085, .745, gold), (.17, .24, .88, dark),
):
    drum(radius, depth, z, mat)
for radius in (.79, 1.08, 1.14):
    rim(radius, .009, .5, gold)
for i in range(24):
    ang = math.tau * i / 24
    sphere(.033 if i % 3 == 0 else .015, (.94 * math.cos(ang), .94 * math.sin(ang), .5), ivory)

hub = mount("Vertical spindle", 2.67)
spin(hub, 1, .45)
outer = mount("Meridian", parent=hub, tilt=90)
rim(1.71, .056, 0, gold, outer)
for sign in (-1, 1):
    drum(.108, .23, sign * 1.71, gold, hub)
    sphere(.102, (0, 0, sign * 1.83), teal, hub)
    sphere(.089, (sign * 1.71, 0, 0), ivory, outer)
for i in range(32):
    a = math.tau * i / 32
    sphere(.021, (1.71 * math.cos(a), 1.71 * math.sin(a), .054), dark, outer)

for radius, tilt, turns, phase, mat, planet, size in (
    (1.39, 36, -1, 1.2, teal, ivory, .205),
    (.98, -56, 1, .1, gold, teal, .149),
):
    orbit = mount("Inclined orbit", parent=hub, tilt=tilt)
    rim(radius, .043, 0, mat, orbit)
    rim(radius, .014, -.058, gold, orbit)
    carriage = mount("Carriage", parent=orbit)
    spin(carriage, turns, phase)
    moon = sphere(size, (radius, 0, 0), planet, carriage)
    rim(size, .012, 0, gold, moon)
    sphere(.078, (-radius, 0, 0), gold, carriage)

sphere(.59, (0, 0, 0), sun, hub)
equator = mount("Solar equator", parent=hub, tilt=22)
for z in (-.065, .065):
    rim(.594, .012, z, gold, equator)


def aim(obj, point):
    obj.rotation_euler = (Vector(point) - obj.location).to_track_quat("-Z", "Y").to_euler()


for loc, energy, size, tint in (
    ((-3.5, -4, 7), 820, 4, (1, .83, .67)),
    ((2, 3.5, 5), 1100, 3, (.37, .82, 1)),
    ((4, -2, 3.8), 340, 2, (1, .53, .28)),
):
    bpy.ops.object.light_add(type="AREA", location=loc)
    lamp = bpy.context.object
    lamp.data.energy, lamp.data.size, lamp.data.color = energy, size, tint
    aim(lamp, (0, 0, 2.15))

bpy.ops.object.camera_add(location=(3.6, -10.2, 6.05))
sc.camera = bpy.context.object
sc.camera.data.lens = 54
aim(sc.camera, (0, 0, 2.20))
sc.frame_set(1)
if os.environ.get("RENDER_FARM_BUILD_ONLY") == "1":
    raise SystemExit(0)
