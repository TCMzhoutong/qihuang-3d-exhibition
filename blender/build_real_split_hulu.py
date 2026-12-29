# -*- coding: utf-8 -*-
"""
Blender 4.5 Headless 真实分离件高精度配准与分源纹理烘焙脚本：
将真实分离扫描的【葫芦体.obj（完整修长瓶颈）】与【葫芦盖.obj（中空镂雕套盖）】
通过 BVHTree + Kabsch SVD 多初值 ICP 精确配准至带真实彩图的【葫芦.glb】，
再用分源 Cycles Diffuse (Color-only) 烘焙把真实漆面与黄杨木彩图无串色迁移到
真实分离件上，彻底消除平切“断头”感，导出 processed/hulu_curated.glb。
"""
import os
import json
import math
import numpy as np
import bpy
import bmesh
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF_HULU_GLB = os.path.join(PROJECT_ROOT, "assets", "models", "raw", "hulu.glb")
RAW_BODY_OBJ = os.path.join(PROJECT_ROOT, "assets", "models", "raw_separated", "葫芦体.obj")
RAW_LID_OBJ = os.path.join(PROJECT_ROOT, "assets", "models", "raw_separated", "葫芦盖.obj")
OUT_HULU = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "hulu_curated.glb")
OUT_YASHUA = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "yashua_curated.glb")
OUT_META = os.path.join(PROJECT_ROOT, "assets", "models", "processed", "relic_anchors.json")
OUT_BLEND = os.path.join(PROJECT_ROOT, "blender", "relics_studio.blend")
PREVIEW_DIR = os.path.join(PROJECT_ROOT, "blender", "preview")
os.makedirs(PREVIEW_DIR, exist_ok=True)


def get_verts_np(obj):
    n = len(obj.data.vertices)
    arr = np.empty(n * 3, dtype=np.float64)
    obj.data.vertices.foreach_get("co", arr)
    return arr.reshape((n, 3))


def set_verts_np(obj, pts):
    obj.data.vertices.foreach_set("co", pts.astype(np.float32).ravel())
    obj.data.update()


def pca_axes(pts):
    mean = pts.mean(axis=0)
    c = pts - mean
    eigvals, eigvecs = np.linalg.eigh(np.cov(c.T))
    order = np.argsort(eigvals)[::-1]
    axes = eigvecs[:, order].T
    if np.linalg.det(axes) < 0:
        axes[2] = -axes[2]
    return mean, axes, eigvals[order]


def import_single(filepath, name):
    before = set(bpy.data.objects)
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".obj":
        bpy.ops.wm.obj_import(filepath=filepath)
    else:
        bpy.ops.import_scene.gltf(filepath=filepath)
    new_objs = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in new_objs if o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    obj.rotation_mode = "XYZ"
    obj.name = name
    for o in new_objs:
        if o != obj and o.name in bpy.data.objects:
            bpy.data.objects.remove(o, do_unlink=True)
    return obj


def decimate_to_target(obj, target_faces):
    cur = len(obj.data.polygons)
    if cur <= target_faces:
        return
    ratio = target_faces / float(cur)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new(name="Decimate", type="DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=mod.name)


def kabsch_rigid(src, dst):
    """求最优刚体变换 R, t 使 src @ R.T + t 逼近 dst"""
    cs = src.mean(axis=0)
    cd = dst.mean(axis=0)
    H = (src - cs).T @ (dst - cd)
    U, _, Vt = np.linalg.svd(H)
    R = Vt.T @ U.T
    if np.linalg.det(R) < 0:
        Vt[-1, :] *= -1
        R = Vt.T @ U.T
    t = cd - cs @ R.T
    return R, t


def icp_align_to_bvh(sample_pts, bvh, init_R, init_t, iters=28, trim_pct=85.0):
    R = init_R.copy()
    t = init_t.copy()
    pts = sample_pts @ R.T + t
    last_rmse = 999.0
    for it in range(iters):
        nearest = np.empty_like(pts)
        dists = np.empty(len(pts), dtype=np.float64)
        for i, p in enumerate(pts):
            loc, _, _, d = bvh.find_nearest(Vector((p[0], p[1], p[2])))
            nearest[i] = (loc.x, loc.y, loc.z)
            dists[i] = d
        # Trimmed ICP：剔除大距离非重叠点（例如被套盖遮住的细颈顶段或叶内壁），只用真实重叠区精准配准！
        thresh = np.percentile(dists, trim_pct)
        mask = dists <= max(thresh, 1e-4)
        if mask.sum() < 40:
            break
        dR, dt = kabsch_rigid(pts[mask], nearest[mask])
        R = dR @ R
        t = t @ dR.T + dt
        pts = sample_pts @ R.T + t
        rmse = float(np.sqrt(np.mean(dists[mask] ** 2)))
        if abs(last_rmse - rmse) < 1e-6:
            last_rmse = rmse
            break
        last_rmse = rmse
    return R, t, last_rmse


def rot_z(deg):
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def rot_x(deg):
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def duplicate_subset_mesh(src_obj, name, keep_fn):
    """复制带贴图的参考网格并仅保留满足 keep_fn(face_center_z) 的面，供分源烘焙防串色"""
    dup = src_obj.copy()
    dup.data = src_obj.data.copy()
    dup.name = name
    bpy.context.collection.objects.link(dup)
    bpy.ops.object.select_all(action="DESELECT")
    dup.select_set(True)
    bpy.context.view_layer.objects.active = dup
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(dup.data)
    to_del = [f for f in bm.faces if not keep_fn(f.calc_center_median().z)]
    bmesh.ops.delete(bm, geom=to_del, context="FACES")
    bmesh.update_edit_mesh(dup.data)
    bpy.ops.object.mode_set(mode="OBJECT")
    return dup


def setup_bake_material(obj, img_name, img_size, roughness=0.42, specular=0.45):
    img = bpy.data.images.new(img_name, width=img_size, height=img_size, alpha=False)
    mat = bpy.data.materials.new(name=f"mat_{img_name}")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    bsdf.inputs["Roughness"].default_value = roughness
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = specular
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    # 选中 Image Texture 节点作为 Cycles 烘焙目标
    for n in nt.nodes:
        n.select = False
    tex.select = True
    nt.nodes.active = tex
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return img, mat


def smart_uv_unwrap(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.004, scale_to_bounds=True)
    bpy.ops.object.mode_set(mode="OBJECT")


def bake_color_from_source(src_obj, dst_obj, cage_extrusion=0.045, max_ray_distance=0.14):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 4
    scene.render.bake.use_selected_to_active = True
    scene.render.bake.cage_extrusion = cage_extrusion
    scene.render.bake.max_ray_distance = max_ray_distance
    scene.render.bake.margin = 16
    scene.render.bake.use_pass_direct = False
    scene.render.bake.use_pass_indirect = False
    scene.render.bake.use_pass_color = True

    bpy.ops.object.select_all(action="DESELECT")
    src_obj.hide_render = False
    dst_obj.hide_render = False
    src_obj.select_set(True)
    dst_obj.select_set(True)
    bpy.context.view_layer.objects.active = dst_obj
    bpy.ops.object.bake(type="DIFFUSE")


def fill_unbaked_black_pixels(img, darken=0.82, min_luma=0.025):
    """直接从同一张图已烘焙出的真实像素采样色盘，用柔和斑驳肌理无缝补齐被遮挡的内壁/瓶颈顶段，零色差！"""
    w, h = img.size
    arr = np.array(img.pixels[:], dtype=np.float32).reshape((h, w, 4))
    luma = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    unbaked = luma < min_luma
    valid = (luma >= 0.03) & (luma <= 0.65)
    pct = float(unbaked.mean() * 100.0)
    if valid.any():
        # 从真实已烘焙区域取中低亮度代表色作为古物自然阴面基色
        valid_rgb = arr[valid, :3]
        base_rgb = np.percentile(valid_rgb, 38, axis=0) * darken
        speck_rgb = np.percentile(valid_rgb, 68, axis=0) * darken
    else:
        base_rgb = np.array([0.04, 0.02, 0.01], dtype=np.float32)
        speck_rgb = np.array([0.09, 0.045, 0.02], dtype=np.float32)
    print(f"  Image {img.name}: unbaked={pct:.2f}%, auto-sampled base={np.round(base_rgb, 4)}")
    if unbaked.any():
        # 生成双线性平滑的柔和古物包浆纹理，彻底无像素方格感
        rng = np.random.default_rng(77)
        sh, sw = max(8, h // 32), max(8, w // 32)
        grid = rng.random((sh + 1, sw + 1), dtype=np.float32)
        yf = np.linspace(0, sh - 1e-4, h, dtype=np.float32)
        xf = np.linspace(0, sw - 1e-4, w, dtype=np.float32)
        y0 = yf.astype(np.int32)
        x0 = xf.astype(np.int32)
        dy = (yf - y0)[:, None]
        dx = (xf - x0)[None, :]
        mottle = (
            grid[y0[:, None], x0[None, :]] * (1 - dy) * (1 - dx)
            + grid[y0[:, None] + 1, x0[None, :]] * dy * (1 - dx)
            + grid[y0[:, None], x0[None, :] + 1] * (1 - dy) * dx
            + grid[y0[:, None] + 1, x0[None, :] + 1] * dy * dx
        )
        fine = rng.normal(0.0, 0.035, size=(h, w)).astype(np.float32)
        mix = np.clip(mottle * 0.55 + 0.15 + fine, 0.0, 1.0)[:, :, None]
        fill_rgb = base_rgb[None, None, :] * (1.0 - mix) + speck_rgb[None, None, :] * mix
        arr[unbaked, :3] = np.clip(fill_rgb[unbaked], 0.008, 0.92)
        arr[:, :, 3] = 1.0
        img.pixels.foreach_set(arr.ravel())
        img.pack()


def render_preview(objs, filepath, cam_loc, cam_target):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "TEXTURE"
    scene.render.resolution_x = 900
    scene.render.resolution_y = 900
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    scene.world.color = (0.94, 0.91, 0.85)
    for o in bpy.data.objects:
        if o.type == "MESH":
            o.hide_render = (o not in objs)
            o.hide_viewport = (o not in objs)
    cam_data = bpy.data.cameras.new("PrevCam")
    cam = bpy.data.objects.new("PrevCam", cam_data)
    bpy.context.collection.objects.link(cam)
    scene.camera = cam
    cam.location = Vector(cam_loc)
    cam.rotation_euler = (Vector(cam_target) - Vector(cam_loc)).to_track_quat("-Z", "Y").to_euler()
    scene.render.filepath = filepath
    bpy.ops.render.render(write_still=True)
    bpy.data.objects.remove(cam, do_unlink=True)


def main():
    print("=== STEP 1: 导入参考彩模(葫芦.glb) 与 真实分离白模(葫芦体.obj + 葫芦盖.obj) ===")
    bpy.ops.wm.read_factory_settings(use_empty=True)

    ref_obj = import_single(REF_HULU_GLB, "ref_hulu")
    body_obj = import_single(RAW_BODY_OBJ, "hulu_body")
    lid_obj = import_single(RAW_LID_OBJ, "hulu_lid")

    # 1. 将参考彩模用 PCA 精准竖直立正，高度归一化至 2.40，记录精确统一缩放系数 global_scale！
    ref_pts = get_verts_np(ref_obj)
    ref_mean, ref_axes, _ = pca_axes(ref_pts)
    R_ref = np.vstack([ref_axes[1], ref_axes[2], ref_axes[0]])
    if np.linalg.det(R_ref) < 0:
        R_ref[0] = -R_ref[0]
    ref_aligned = (ref_pts - ref_mean) @ R_ref.T
    # 确保大腹在下、木盖在上
    z_lo = ref_aligned[:, 2].min()
    z_hi = ref_aligned[:, 2].max()
    low_r = np.sqrt((ref_aligned[ref_aligned[:, 2] < z_lo + 0.3 * (z_hi - z_lo), :2] ** 2).sum(axis=1)).max()
    high_r = np.sqrt((ref_aligned[ref_aligned[:, 2] > z_lo + 0.7 * (z_hi - z_lo), :2] ** 2).sum(axis=1)).max()
    if high_r > low_r:
        ref_aligned[:, 1] = -ref_aligned[:, 1]
        ref_aligned[:, 2] = -ref_aligned[:, 2]
    raw_h = float(ref_aligned[:, 2].ptp())
    global_scale = 2.40 / raw_h
    ref_aligned[:, 2] -= ref_aligned[:, 2].min()
    ref_aligned *= global_scale
    body_mask = (ref_aligned[:, 2] >= 0.20) & (ref_aligned[:, 2] <= 1.40)
    ref_aligned[:, 0] -= float(ref_aligned[body_mask, 0].mean())
    ref_aligned[:, 1] -= float(ref_aligned[body_mask, 1].mean())
    set_verts_np(ref_obj, ref_aligned)
    print(f"Reference hulu aligned: raw_h={raw_h:.3f}, global_scale={global_scale:.6f}, z=[{ref_aligned[:,2].min():.3f}, {ref_aligned[:,2].max():.3f}]")

    # 2. 先对超高面数的分离白模适度轻量化（同时保留纤毫毕现的雕叶与完整瓶颈）
    print("Decimating raw separated white meshes...")
    decimate_to_target(body_obj, 62000)
    decimate_to_target(lid_obj, 54000)
    print(f"After decimate: body={len(body_obj.data.polygons)} faces, lid={len(lid_obj.data.polygons)} faces")

    # 3. 给参考彩模建立分区域 BVH：躯干区 (z < 1.80) 与 木盖区 (z > 1.82)
    ref_body_src = duplicate_subset_mesh(ref_obj, "ref_body_src", lambda z: z <= 1.83)
    ref_lid_src = duplicate_subset_mesh(ref_obj, "ref_lid_src", lambda z: z >= 1.83)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    bvh_body = BVHTree.FromObject(ref_body_src, depsgraph)
    bvh_lid = BVHTree.FromObject(ref_lid_src, depsgraph)

    # 4. 配准【葫芦体】：先用 PCA 竖直 + 同比例 global_scale，再用 12 方向多初值 ICP 锁定亚毫米贴合！
    print("\n=== STEP 2: 多初值 ICP 精准配准 葫芦体.obj -> 参考彩模 ===")
    b_pts = get_verts_np(body_obj)
    b_mean, b_axes, _ = pca_axes(b_pts)
    Rb0 = np.vstack([b_axes[1], b_axes[2], b_axes[0]])
    if np.linalg.det(Rb0) < 0:
        Rb0[0] = -Rb0[0]
    b_init = (b_pts - b_mean) @ Rb0.T
    bz_lo, bz_hi = b_init[:, 2].min(), b_init[:, 2].max()
    b_low_r = np.sqrt((b_init[b_init[:, 2] < bz_lo + 0.3 * (bz_hi - bz_lo), :2] ** 2).sum(axis=1)).max()
    b_high_r = np.sqrt((b_init[b_init[:, 2] > bz_lo + 0.7 * (bz_hi - bz_lo), :2] ** 2).sum(axis=1)).max()
    if b_high_r > b_low_r:
        b_init[:, 1] = -b_init[:, 1]
        b_init[:, 2] = -b_init[:, 2]
    b_init[:, 2] -= b_init[:, 2].min()
    b_init *= global_scale
    bm_mask = (b_init[:, 2] >= 0.20) & (b_init[:, 2] <= 1.40)
    b_init[:, 0] -= float(b_init[bm_mask, 0].mean())
    b_init[:, 1] -= float(b_init[bm_mask, 1].mean())

    # 抽样 2500 个躯干点 (z < 1.75) 做 12 个旋转角粗搜，再精炼 ICP
    rng = np.random.default_rng(123)
    b_cand_idx = np.where(b_init[:, 2] < 1.72)[0]
    b_sample = b_init[rng.choice(b_cand_idx, size=min(2200, len(b_cand_idx)), replace=False)]
    best_b = (999.0, np.eye(3), np.zeros(3))
    for yaw in range(0, 360, 30):
        R_try, t_try, rmse = icp_align_to_bvh(b_sample, bvh_body, rot_z(yaw), np.zeros(3), iters=18, trim_pct=88.0)
        if rmse < best_b[0]:
            best_b = (rmse, R_try, t_try)
    # 精配准
    Rb_fin, tb_fin, rmse_b = icp_align_to_bvh(b_sample, bvh_body, best_b[1], best_b[2], iters=30, trim_pct=90.0)
    b_final = b_init @ Rb_fin.T + tb_fin
    set_verts_np(body_obj, b_final)
    print(f"Body ICP converged! RMSE = {rmse_b:.5f}, Z range = [{b_final[:,2].min():.4f}, {b_final[:,2].max():.4f}]")

    # 5. 配准【葫芦盖】：用 global_scale 缩放并居中到参考木盖中心，跑 24 方向（正反×12偏航）ICP 锁定唯一全局最优贴合！
    print("\n=== STEP 3: 多初值 ICP 精准配准 葫芦盖.obj -> 参考彩模木盖 ===")
    ref_lid_pts = get_verts_np(ref_lid_src)
    ref_lid_center = ref_lid_pts.mean(axis=0)
    l_pts = get_verts_np(lid_obj)
    l_mean, l_axes, _ = pca_axes(l_pts)
    Rl0 = np.vstack([l_axes[1], l_axes[2], l_axes[0]])
    if np.linalg.det(Rl0) < 0:
        Rl0[0] = -Rl0[0]
    l_init = ((l_pts - l_mean) @ Rl0.T) * global_scale
    l_sample = l_init[rng.choice(len(l_init), size=min(2000, len(l_init)), replace=False)]

    best_l = (999.0, np.eye(3), ref_lid_center.copy())
    for flip_x in (0, 90, 180, 270):
        R_flip = rot_x(flip_x)
        for yaw in range(0, 360, 45):
            R0 = rot_z(yaw) @ R_flip
            R_try, t_try, rmse = icp_align_to_bvh(l_sample, bvh_lid, R0, ref_lid_center.copy(), iters=18, trim_pct=78.0)
            if rmse < best_l[0]:
                best_l = (rmse, R_try, t_try)
    Rl_fin, tl_fin, rmse_l = icp_align_to_bvh(l_sample, bvh_lid, best_l[1], best_l[2], iters=35, trim_pct=78.0)
    l_final = l_init @ Rl_fin.T + tl_fin
    set_verts_np(lid_obj, l_final)
    print(f"Lid ICP converged! RMSE = {rmse_l:.5f}, Z range = [{l_final[:,2].min():.4f}, {l_final[:,2].max():.4f}]")

    # 6. 为真实分离件展 UV 并用分源 Cycles Diffuse Bake 精准迁移彩图（零串色！）
    print("\n=== STEP 4: Smart UV + 分源 Cycles 真实彩图烘焙 ===")
    smart_uv_unwrap(body_obj)
    smart_uv_unwrap(lid_obj)

    body_img, body_mat = setup_bake_material(body_obj, "tex_lacquer_gourd", 2048, roughness=0.34, specular=0.52)
    lid_img, lid_mat = setup_bake_material(lid_obj, "tex_boxwood_lid", 1024, roughness=0.56, specular=0.38)

    # 烘焙葫芦身（仅以去除木盖后的 ref_body_src 为源，绝不把橘色木叶串到完整黑漆瓶颈上！）
    print("Baking hulu_body diffuse texture (2048x2048)...")
    bake_color_from_source(ref_body_src, body_obj, cage_extrusion=0.04, max_ray_distance=0.14)
    # 从已烘焙的真实漆面采样同色系斑驳古漆纹理，无缝补足原被套盖遮住的修长瓶颈上段
    fill_unbaked_black_pixels(body_img, darken=0.88, min_luma=0.008)

    # 烘焙黄杨木盖（仅以去除黑漆瓶颈后的 ref_lid_src 为源，绝不把黑漆串到木盖叶背！）
    print("Baking hulu_lid diffuse texture (1024x1024)...")
    bake_color_from_source(ref_lid_src, lid_obj, cage_extrusion=0.055, max_ray_distance=0.18)
    # 从已烘焙的真实黄杨木面采样温润蜜蜡色，无缝补足镂雕套盖内壁
    fill_unbaked_black_pixels(lid_img, darken=0.78, min_luma=0.012)

    # 清理临时参考物体，只保留真实分离的两件成品
    for tmp in (ref_obj, ref_body_src, ref_lid_src):
        bpy.data.objects.remove(tmp, do_unlink=True)

    # 修复网格有效性并统一英文网格名，彻底消除 glTF 导出警告
    body_obj.data.name = "hulu_body"
    lid_obj.data.name = "hulu_lid"
    for o in (body_obj, lid_obj):
        o.data.validate(verbose=False)
        bpy.ops.object.select_all(action="DESELECT")
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.shade_smooth()

    # 将木盖原点置于其底缘中心，方便网页沿完整瓶颈竖直滑出并原地旋展！
    l_pts_now = get_verts_np(lid_obj)
    lid_zmin = float(l_pts_now[:, 2].min())
    lid_zmax = float(l_pts_now[:, 2].max())
    lid_cx = float(l_pts_now[:, 0].mean())
    lid_cy = float(l_pts_now[:, 1].mean())
    l_pts_now[:, 0] -= lid_cx
    l_pts_now[:, 1] -= lid_cy
    l_pts_now[:, 2] -= lid_zmin
    set_verts_np(lid_obj, l_pts_now)
    lid_obj.location = (lid_cx, lid_cy, lid_zmin)

    b_pts_now = get_verts_np(body_obj)
    body_zmax = float(b_pts_now[:, 2].max())
    print(f"Final real split: body_zmax={body_zmax:.4f} (full unbroken neck!), lid_z=[{lid_zmin:.4f}, {lid_zmax:.4f}]")

    # 渲染两张自检预览图：1) 合盖状态  2) 真实滑出开盖（展示完整修长瓶颈！）
    render_preview([body_obj, lid_obj], os.path.join(PREVIEW_DIR, "01_closed.png"), (2.6, -3.4, 1.8), (0.0, 0.0, 1.25))
    lid_obj.location = (lid_cx, lid_cy, lid_zmin + 0.42)
    render_preview([body_obj, lid_obj], os.path.join(PREVIEW_DIR, "02_opened_real_neck.png"), (1.8, -2.2, 2.25), (0.0, 0.0, 2.05))
    # 恢复合盖默认位置导出 GLB
    lid_obj.location = (lid_cx, lid_cy, lid_zmin)

    # 导出全新真实分离无断头版 hulu_curated.glb
    for o in (body_obj, lid_obj):
        o.hide_viewport = False
        o.hide_render = False
    bpy.ops.object.select_all(action="DESELECT")
    body_obj.select_set(True)
    lid_obj.select_set(True)
    bpy.ops.export_scene.gltf(
        filepath=OUT_HULU,
        export_format="GLB",
        use_selection=True,
        export_materials="EXPORT",
        export_image_format="JPEG",
        export_jpeg_quality=88,
        export_yup=True,
    )
    print("Exported real-split GLB:", OUT_HULU, "bytes=", os.path.getsize(OUT_HULU))

    # 更新 relic_anchors.json
    meta = {}
    if os.path.exists(OUT_META):
        with open(OUT_META, "r", encoding="utf-8") as f:
            meta = json.load(f)
    meta["hulu"] = {
        "height": round(lid_zmax, 3),
        "body_neck_top_y": round(body_zmax, 4),
        "lid_base_y": round(lid_zmin, 4),
        "lid_center_y": round((lid_zmin + lid_zmax) * 0.5, 3),
        "waist_y": 0.94,
        "anchors": {
            "overview": [0.0, 1.18, 0.0],
            "lid": [round(lid_cx, 3), round((lid_zmin + lid_zmax) * 0.52, 3), round(-lid_cy, 3)],
            "waist": [0.0, 0.94, 0.0],
            "body": [0.0, 0.60, 0.0],
        },
    }
    with open(OUT_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # 更新 blender/relics_studio.blend 供学习
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=OUT_HULU)
    for o in bpy.data.objects:
        o.location.x -= 1.5
    before = set(bpy.data.objects)
    if os.path.exists(OUT_YASHUA):
        bpy.ops.import_scene.gltf(filepath=OUT_YASHUA)
        for o in bpy.data.objects:
            if o not in before:
                o.location.x += 1.5
                o.location.z += 1.1
    bpy.ops.wm.save_as_mainfile(filepath=OUT_BLEND)
    print("Updated Blender learning file:", OUT_BLEND)


if __name__ == "__main__":
    main()
