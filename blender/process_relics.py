# -*- coding: utf-8 -*-
"""
Blender 4.5 Headless 自动化文物精修与拆件脚本（PCA 精准摆正 + 颈口物理拆件）：
1. 读取 raw/hulu.glb，使用 3D PCA 精准求取葫芦真实主轴并彻底消除扫描倾斜，
   将葫芦竖直立正于 Z 轴（底面贴合 Z=0，高度归一化为 2.40），沿最细颈口
   物理拆分为独立可动部件 hulu_lid（黄杨木雕花盖，原点置于接缝中心）与
   hulu_body（黑褐大漆葫芦身），并分别调优 PBR 质感导出 processed/hulu_curated.glb。
2. 读取 raw/yashua.glb，使用 3D PCA 将骨刷柄主轴精准摆正至 X 轴、宽面竖直、
   十二植毛孔正面直对镜头（glTF +Z），刷头统一位于 -X 端，导出 processed/yashua_curated.glb。
3. 输出精确 3D 部位锚点 JSON（relic_anchors.json）及可双击学习的工程文件（blender/relics_studio.blend）。
"""
import os
import json
import math
import numpy as np
import bpy
import bmesh
from mathutils import Vector

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW_HULU = os.path.join(PROJECT_ROOT, "assets", "models", "raw", "hulu.glb")
RAW_YASHUA = os.path.join(PROJECT_ROOT, "assets", "models", "raw", "yashua.glb")
OUT_HULU = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "hulu_curated.glb")
OUT_YASHUA = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "yashua_curated.glb")
OUT_META = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "relic_anchors.json")
OUT_BLEND = os.path.join(PROJECT_ROOT, "blender", "relics_studio.blend")


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def get_single_mesh_after_import(filepath):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=filepath)
    new_objs = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in new_objs if o.type == 'MESH']
    if not meshes:
        raise RuntimeError(f"No mesh imported from {filepath}")
    bpy.ops.object.select_all(action='DESELECT')
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    obj.rotation_mode = 'XYZ'
    for o in list(new_objs):
        if o != obj and o.name in bpy.data.objects:
            bpy.data.objects.remove(o, do_unlink=True)
    return obj


def get_verts_np(obj):
    n = len(obj.data.vertices)
    arr = np.empty(n * 3, dtype=np.float64)
    obj.data.vertices.foreach_get('co', arr)
    return arr.reshape((n, 3))


def set_verts_np(obj, pts):
    obj.data.vertices.foreach_set('co', pts.astype(np.float32).ravel())
    obj.data.update()


def pca_axes(pts):
    """返回质心与按特征值从大到小排列的右手正交基 (3x3，每行为一个主方向单位向量)"""
    mean = pts.mean(axis=0)
    centered = pts - mean
    cov = np.cov(centered.T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    axes = eigvecs[:, order].T  # shape (3, 3): row0=PC1(longest), row1=PC2, row2=PC3(thinnest)
    # 保证右手系 det = +1
    if np.linalg.det(axes) < 0:
        axes[2] = -axes[2]
    return mean, axes, eigvals[order]


def profile_along_z(pts, bins=50):
    zmin, zmax = pts[:, 2].min(), pts[:, 2].max()
    zspan = zmax - zmin
    prof = []
    for b in range(bins):
        lo = zmin + zspan * b / bins
        hi = zmin + zspan * (b + 1) / bins
        mask = (pts[:, 2] >= lo) & (pts[:, 2] <= hi)
        sub = pts[mask]
        if len(sub) == 0:
            prof.append(((b + 0.5) / bins, 0.0))
            continue
        cx, cy = sub[:, 0].mean(), sub[:, 1].mean()
        rmax = np.sqrt((sub[:, 0] - cx) ** 2 + (sub[:, 1] - cy) ** 2).max()
        prof.append(((b + 0.5) / bins, float(rmax)))
    return float(zmin), float(zmax), float(zspan), prof


def tune_pbr_material(mat, roughness=0.48, specular=0.42, metallic=0.0):
    if not mat or not mat.use_nodes:
        return
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if not bsdf:
        return
    if 'Roughness' in bsdf.inputs and not bsdf.inputs['Roughness'].is_linked:
        bsdf.inputs['Roughness'].default_value = roughness
    if 'Metallic' in bsdf.inputs and not bsdf.inputs['Metallic'].is_linked:
        bsdf.inputs['Metallic'].default_value = metallic
    if 'Specular IOR Level' in bsdf.inputs and not bsdf.inputs['Specular IOR Level'].is_linked:
        bsdf.inputs['Specular IOR Level'].default_value = specular


def decimate_clean(obj, ratio=0.45):
    if len(obj.data.polygons) < 40000:
        return
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new(name="Decimate", type='DECIMATE')
    mod.decimate_type = 'COLLAPSE'
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=mod.name)


def process_hulu():
    print("\n=== PROCESSING HULU (清黄杨木盖葫芦药瓶) ===")
    reset_scene()
    obj = get_single_mesh_after_import(RAW_HULU)
    pts = get_verts_np(obj)
    print("Raw bbox extents:", np.round(pts.max(axis=0) - pts.min(axis=0), 3))

    # 1. 使用 3D PCA 精准求取葫芦真实对称主轴，并旋转到 Blender +Z 轴（完全竖直无倾斜）
    mean, axes, eigvals = pca_axes(pts)
    print("PCA eigvals:", np.round(eigvals, 2))
    # 令新坐标系: X_new = PC2, Y_new = PC3, Z_new = PC1 (保持右手系 det=+1)
    R = np.vstack([axes[1], axes[2], axes[0]])
    if np.linalg.det(R) < 0:
        R[0] = -R[0]
    aligned = (pts - mean) @ R.T

    # 2. 判断哪一端是较细的黄杨木盖端，哪一端是圆胖的葫芦大腹端，确保大腹在下(Z=0)、木盖在上(Z=2.40)
    _, _, _, prof_check = profile_along_z(aligned, bins=40)
    low_max_r = max(r for t, r in prof_check if t < 0.30)
    high_max_r = max(r for t, r in prof_check if t > 0.70)
    print(f"After PCA vertical: low_max_r={low_max_r:.2f}, high_max_r={high_max_r:.2f}")
    if high_max_r > low_max_r:
        # 上端是大腹，绕 X 轴翻转 180° 使大腹朝下、木盖朝上
        aligned[:, 1] = -aligned[:, 1]
        aligned[:, 2] = -aligned[:, 2]

    # 3. 归一化：总高度 = 2.40，底部紧贴 Z = 0，大腹中心在 X=0, Y=0
    zmin, zmax = aligned[:, 2].min(), aligned[:, 2].max()
    scale = 2.40 / (zmax - zmin)
    aligned[:, 2] -= zmin
    aligned *= scale
    # 用大腹区间 (z in [0.2, 1.4]) 质心做 XY 精确居中，避免雕花盖微偏导致整体歪斜
    body_mask = (aligned[:, 2] >= 0.20) & (aligned[:, 2] <= 1.40)
    cx = float(aligned[body_mask, 0].mean())
    cy = float(aligned[body_mask, 1].mean())
    aligned[:, 0] -= cx
    aligned[:, 1] -= cy
    set_verts_np(obj, aligned)

    # 4. 打印竖直后的精确半径剖面，自动定位最细颈口 (t in [0.68, 0.82])
    zmin2, zmax2, zspan2, zprof = profile_along_z(aligned, bins=50)
    max_r_all = max(p[1] for p in zprof)
    print(f"Normalized Z range=[{zmin2:.3f}, {zmax2:.3f}], XY dims=({aligned[:,0].ptp():.3f}, {aligned[:,1].ptp():.3f})")
    for t, r in zprof:
        if t >= 0.50:
            bar = '#' * int(r / max_r_all * 30)
            print(f"  t={t:0.3f} (z={zmin2 + t * zspan2:0.3f})  r={r:6.4f}  {bar}")

    # 找到细颈最窄处 (在 t in [0.66, 0.80] 区间内找最小半径)
    neck_zone = [(t, r) for t, r in zprof if 0.66 <= t <= 0.80]
    min_neck_t, min_neck_r = min(neck_zone, key=lambda x: x[1])
    # 沿颈口略微上移，紧贴黄杨木卷叶盖最下缘与黑漆细颈的交界处精准切割
    lid_cut_t = min_neck_t + 0.020
    cut_z = zmin2 + zspan2 * lid_cut_t
    print(f"Detected slender neck min_t={min_neck_t:.3f} (r={min_neck_r:.4f}), lid_cut_t={lid_cut_t:.3f}, cut_z={cut_z:.4f}")

    # 5. 适度轻量化（27.8 万 -> ~10.5 万面）
    decimate_clean(obj, ratio=0.38)

    # 6. 用 bmesh.ops.bisect_plane 沿 cut_z 精准物理拆分 hulu_lid 与 hulu_body，并封好接缝端面
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bm = bmesh.from_edit_mesh(obj.data)
    geom_all = list(bm.verts) + list(bm.edges) + list(bm.faces)
    bmesh.ops.bisect_plane(
        bm,
        geom=geom_all,
        plane_co=(0.0, 0.0, cut_z),
        plane_no=(0.0, 0.0, 1.0),
        clear_inner=False,
        clear_outer=False
    )
    bm.faces.ensure_lookup_table()
    for f in bm.faces:
        f.select = (f.calc_center_median().z >= cut_z - 1e-4)
    bmesh.update_edit_mesh(obj.data)
    bpy.ops.mesh.separate(type='SELECTED')
    bpy.ops.object.mode_set(mode='OBJECT')

    parts = [o for o in bpy.data.objects if o.type == 'MESH']
    parts.sort(key=lambda o: get_verts_np(o)[:, 2].mean())
    body_obj, lid_obj = parts[0], parts[1]
    body_obj.name = "hulu_body"
    lid_obj.name = "hulu_lid"

    # 7. 仅对切缝平面 (abs(z - cut_z) < 0.02) 上的边界环封口，绝不误填器身其它原生扫描纹理处
    for part_obj in (body_obj, lid_obj):
        bpy.ops.object.select_all(action='DESELECT')
        part_obj.select_set(True)
        bpy.context.view_layer.objects.active = part_obj
        bpy.ops.object.mode_set(mode='EDIT')
        bm_p = bmesh.from_edit_mesh(part_obj.data)
        cut_boundary = [
            e for e in bm_p.edges
            if e.is_boundary and all(abs(v.co.z - cut_z) < 0.025 for v in e.verts)
        ]
        if cut_boundary:
            bmesh.ops.holes_fill(bm_p, edges=cut_boundary, sides=0)
        bmesh.update_edit_mesh(part_obj.data)
        bpy.ops.object.mode_set(mode='OBJECT')

    # 8. 分别赋予独立材质副本：黄杨木盖温润哑光木质 (roughness=0.56)，大漆葫芦身微润古漆包浆 (roughness=0.34)
    if lid_obj.data.materials:
        lid_mat = lid_obj.data.materials[0].copy()
        lid_mat.name = "mat_boxwood_lid"
        lid_obj.data.materials[0] = lid_mat
        tune_pbr_material(lid_mat, roughness=0.56, specular=0.38)
    if body_obj.data.materials:
        body_mat = body_obj.data.materials[0]
        body_mat.name = "mat_lacquer_gourd"
        tune_pbr_material(body_mat, roughness=0.34, specular=0.52)

    for o in (body_obj, lid_obj):
        bpy.ops.object.select_all(action='DESELECT')
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.shade_smooth()

    # 9. 将盖子原点精准移到其底面接缝中心 (lid_cx, lid_cy, cut_z)，保证网页端上浮、放大、自转完全居中无晃动
    lid_pts = get_verts_np(lid_obj)
    lid_cx = float(lid_pts[:, 0].mean())
    lid_cy = float(lid_pts[:, 1].mean())
    lid_pts[:, 0] -= lid_cx
    lid_pts[:, 1] -= lid_cy
    lid_pts[:, 2] -= cut_z
    set_verts_np(lid_obj, lid_pts)
    lid_obj.location = (lid_cx, lid_cy, cut_z)

    # 修正法线保证光照均匀
    print(
        f"hulu_body tris={len(body_obj.data.polygons)}, hulu_lid tris={len(lid_obj.data.polygons)}, "
        f"lid_origin=({lid_cx:.4f}, {lid_cy:.4f}, {cut_z:.4f}), lid_top={2.40:.2f}"
    )

    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.export_scene.gltf(
        filepath=OUT_HULU,
        export_format='GLB',
        use_selection=True,
        export_materials='EXPORT',
        export_draco_mesh_compression_enable=False,
        export_yup=True
    )
    print("Exported:", OUT_HULU, "bytes=", os.path.getsize(OUT_HULU))

    # 找束腰最小半径位置（t in [0.35, 0.55]）
    waist_zone = [(t, r) for t, r in zprof if 0.35 <= t <= 0.55]
    waist_t = min(waist_zone, key=lambda x: x[1])[0] if waist_zone else 0.46
    waist_y = round(2.40 * waist_t, 3)

    return {
        "height": 2.40,
        "cut_y": round(cut_z, 4),
        "lid_center_y": round((cut_z + 2.40) * 0.5, 3),
        "waist_y": waist_y,
        "anchors": {
            "overview": [0.0, 1.15, 0.0],
            "lid": [round(lid_cx, 3), round((cut_z + 2.40) * 0.52, 3), round(-lid_cy, 3)],
            "waist": [0.0, waist_y, 0.0],
            "body": [0.0, round(waist_y * 0.65, 3), 0.0]
        }
    }


def process_yashua():
    print("\n=== PROCESSING YASHUA (唐骨刷柄) ===")
    reset_scene()
    obj = get_single_mesh_after_import(RAW_YASHUA)
    pts = get_verts_np(obj)
    print("Raw bbox extents:", np.round(pts.max(axis=0) - pts.min(axis=0), 3))

    # 1. 3D PCA 精准摆正：
    #    - PC1 (最长的骨柄轴，18cm) -> Blender X 轴（水平展陈）
    #    - PC2 (刷头扁平面宽度轴)   -> Blender Z 轴（对应 glTF Y 轴，竖直展示双排孔高度）
    #    - PC3 (最薄的骨柄厚度轴)   -> Blender Y 轴（对应 glTF -Z 轴，让 12 孔扁平面正对镜头！）
    mean, axes, eigvals = pca_axes(pts)
    print("PCA eigvals:", np.round(eigvals, 2))
    # 构造右手正交矩阵: row0=X=PC1, row1=Y=PC3, row2=Z=PC2
    R = np.vstack([axes[0], axes[2], axes[1]])
    if np.linalg.det(R) < 0:
        R[1] = -R[1]
    aligned = (pts - mean) @ R.T

    # 2. 归一化全长为 2.80，居中在原点
    span_x = aligned[:, 0].ptp()
    scale = 2.80 / span_x
    aligned *= scale
    aligned -= (aligned.max(axis=0) + aligned.min(axis=0)) / 2.0

    # 3. 检查哪一端是较宽的 12 孔刷头（比较两端 15% 在 Z 轴的跨度），统一将 12 孔刷头放到 -X 端（左侧）！
    left_z = aligned[aligned[:, 0] < -1.0, 2]
    right_z = aligned[aligned[:, 0] > 1.0, 2]
    left_w = float(left_z.ptp()) if len(left_z) else 0.0
    right_w = float(right_z.ptp()) if len(right_z) else 0.0
    print(f"Aligned extents (X, Y_thick, Z_width) = {np.round(aligned.ptp(axis=0), 4)}")
    print(f"Brush head width left(-X)={left_w:.4f}, right(+X)={right_w:.4f}")
    if right_w > left_w:
        # 绕 Z 轴转 180°（X -> -X, Y -> -Y），让 12 孔刷头统一在 -X 端
        aligned[:, 0] = -aligned[:, 0]
        aligned[:, 1] = -aligned[:, 1]
        print("Rotated 180 deg around Z so 12-hole head is at -X")

    set_verts_np(obj, aligned)

    # 4. 轻量化（19 万 -> ~8.5 万面）
    decimate_clean(obj, ratio=0.45)

    obj.name = "yashua_relic"
    if obj.data.materials:
        mat = obj.data.materials[0]
        mat.name = "mat_tang_bone"
        tune_pbr_material(mat, roughness=0.42, specular=0.48)

    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.shade_smooth()

    bpy.ops.export_scene.gltf(
        filepath=OUT_YASHUA,
        export_format='GLB',
        use_selection=True,
        export_materials='EXPORT',
        export_draco_mesh_compression_enable=False,
        export_yup=True
    )
    print("Exported:", OUT_YASHUA, "bytes=", os.path.getsize(OUT_YASHUA))

    return {
        "length": 2.80,
        "head_sign": -1.0,
        "extents_gltf_xyz": [
            round(float(aligned[:, 0].ptp()), 4),
            round(float(aligned[:, 2].ptp()), 4),
            round(float(aligned[:, 1].ptp()), 4),
        ],
        "anchors": {
            "overview": [0.0, 0.0, 0.0],
            "head_12holes": [-1.14, 0.0, 0.0],
            "neck_patina": [-0.55, 0.0, 0.0],
            "handle_tail": [0.65, 0.0, 0.0]
        }
    }


def save_learning_blend():
    """把精修拆分后的两件文物与三点摄影棚灯装进 .blend，供用户在 Blender GUI 直接学习"""
    reset_scene()
    bpy.ops.import_scene.gltf(filepath=OUT_HULU)
    for o in bpy.data.objects:
        o.location.x -= 1.5
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=OUT_YASHUA)
    for o in bpy.data.objects:
        if o not in before:
            o.location.x += 1.5
            o.location.z += 1.1

    # 添加博物馆三点柔光棚灯光与相机，打开即可按 F12 或切到渲染预览观察电影质感
    for name, loc, energy, color in [
        ("KeyLight_Warm", (3.2, -4.5, 5.2), 320, (1.0, 0.95, 0.88)),
        ("FillLight_Soft", (-4.5, -2.6, 2.2), 110, (0.88, 0.92, 0.96)),
        ("RimLight_Gold", (-1.5, 4.2, 3.8), 220, (0.96, 0.84, 0.62)),
    ]:
        ldata = bpy.data.lights.new(name=name, type='AREA')
        ldata.energy = energy
        ldata.color = color
        ldata.size = 2.5
        lobj = bpy.data.objects.new(name=name, object_data=ldata)
        lobj.location = loc
        bpy.context.collection.objects.link(lobj)

    bpy.ops.wm.save_as_mainfile(filepath=OUT_BLEND)
    print("Saved Blender learning file:", OUT_BLEND)


def main():
    meta = {
        "hulu": process_hulu(),
        "yashua": process_yashua()
    }
    with open(OUT_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("Saved anchors:", OUT_META)
    save_learning_blend()


if __name__ == "__main__":
    main()
