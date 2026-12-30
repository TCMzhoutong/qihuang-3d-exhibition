import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { RELICS } from './curatorial-data.js';

// ==================== 全局状态 ====================
const state = {
  entered: false,
  relicId: 'hulu',
  chapterIdx: 0,
  themeIdx: 0, // 0: parchment, 1: bamboo, 2: obsidian
  userFreeOrbit: false,
  manualExplode: false,
  gazeMode: false,
  pointerOverPanel: false,
  transitionSweep: 0, // 切幕扫光脉冲 (1 -> 0)
  parallaxOffset: { x: 0, y: 0 },
  smoothParallax: { x: 0, y: 0 },
  wheelLockUntil: 0,
};

// 选择请求序号与加载状态独立于当前已显示的文物。
let relicSelectionVersion = 0;
let relicLoading = false;
let relicLoadErrorToast = null;

const THEMES = [
  { id: 'parchment', label: '古卷四境' },
  { id: 'obsidian', label: '暗夜展柜' },
];

// DOM 引用
const stageEl = document.getElementById('webgl-stage');
const heroCurtain = document.getElementById('hero-curtain');
const storyPanel = document.getElementById('story-panel');
const calloutSvg = document.getElementById('callout-svg');
const calloutPath = document.getElementById('callout-path');
const calloutDot = document.getElementById('callout-dot');
const calloutPulse = document.getElementById('callout-pulse');
const gazeReticle = document.getElementById('gaze-reticle');
const gazeRing = document.getElementById('gaze-progress');
const gazeLabel = document.getElementById('gaze-label');
const hudModeStatus = document.getElementById('hud-mode-status');
const btnExplode = document.getElementById('btn-explode');
const bgScrollTrack = document.getElementById('bg-scroll-track');
const gazeHotspotsEl = document.getElementById('gaze-hotspots');
const modeToastEl = document.getElementById('mode-toast');

let toastTimer = null;
function showModeToast(msg, duration = 4200) {
  modeToastEl.textContent = msg;
  modeToastEl.classList.add('visible');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => modeToastEl.classList.remove('visible'), duration);
}

// ==================== Three.js 场景与电影级布光 ====================
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(33, window.innerWidth / window.innerHeight, 0.05, 100);
camera.position.set(0.95, 1.38, 4.35);

const renderer = new THREE.WebGLRenderer({
  antialias: true,
  alpha: true,
  powerPreference: 'high-performance',
});
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.16;
stageEl.appendChild(renderer.domElement);

// 博物馆柔光棚 PMREM 环境贴图（彻底消除廉价塑料感）
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
scene.environmentIntensity = 0.72;

// 精致三点展厅布光
const hemiLight = new THREE.HemisphereLight(0xfff9ef, 0x9b8b76, 1.05);
scene.add(hemiLight);

const keyLight = new THREE.DirectionalLight(0xfff4e0, 2.15);
keyLight.position.set(3.2, 5.2, 4.5);
scene.add(keyLight);

const fillLight = new THREE.DirectionalLight(0xd9e4eb, 0.75);
fillLight.position.set(-4.5, 1.8, 2.6);
scene.add(fillLight);

const rimLight = new THREE.DirectionalLight(0xf3d49c, 1.65);
rimLight.position.set(-1.5, 3.8, -4.2);
scene.add(rimLight);

// 轨道控制器（允许用户随时 360° 自由拖动细察）
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.06;
controls.enableZoom = false; // 滚轮优先用于电影分镜叙事，Shift+滚轮或自由模式支持缩放
controls.enablePan = false;
controls.addEventListener('start', () => {
  state.userFreeOrbit = true;
  if (!relicLoading) hudModeStatus.textContent = '自由 360° 细察中';
  calloutSvg.classList.remove('visible');
});

// 柔和地面接触阴影（透明径向纹理，无边界融合进宣纸）
function createContactShadow() {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(128, 128, 8, 128, 128, 124);
  g.addColorStop(0, 'rgba(38, 26, 16, 0.34)');
  g.addColorStop(0.45, 'rgba(38, 26, 16, 0.14)');
  g.addColorStop(1, 'rgba(38, 26, 16, 0.0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 256, 256);
  const tex = new THREE.CanvasTexture(c);
  const mat = new THREE.MeshBasicMaterial({ map: tex, transparent: true, depthWrite: false, opacity: 0.85 });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(2.4, 2.4), mat);
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.y = -0.02;
  return mesh;
}
const shadowPlane = createContactShadow();
scene.add(shadowPlane);

// 文物主舞台容器
const relicRoot = new THREE.Group();
scene.add(relicRoot);

// 共享自定义 GLSL 局部聚光与鎏金扫光 Uniforms
const shaderUniforms = {
  uFocusEnabled: { value: 0.0 },
  uFocusCenter: { value: new THREE.Vector3(0, 1.2, 0) },
  uFocusRadius: { value: 0.8 },
  uSweep: { value: 0.0 },
  uTime: { value: 0.0 },
};

function attachMuseumShader(material) {
  if (!material || material.userData.__museumShaderPatched) return;
  material.userData.__museumShaderPatched = true;
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uFocusEnabled = shaderUniforms.uFocusEnabled;
    shader.uniforms.uFocusCenter = shaderUniforms.uFocusCenter;
    shader.uniforms.uFocusRadius = shaderUniforms.uFocusRadius;
    shader.uniforms.uSweep = shaderUniforms.uSweep;
    shader.uniforms.uTime = shaderUniforms.uTime;

    shader.vertexShader = shader.vertexShader
      .replace(
        '#include <common>',
        `#include <common>
         varying vec3 vRelicWorldPos;`
      )
      .replace(
        '#include <worldpos_vertex>',
        `#include <worldpos_vertex>
         vRelicWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;`
      );

    shader.fragmentShader = shader.fragmentShader
      .replace(
        '#include <common>',
        `#include <common>
         varying vec3 vRelicWorldPos;
         uniform float uFocusEnabled;
         uniform vec3 uFocusCenter;
         uniform float uFocusRadius;
         uniform float uSweep;
         uniform float uTime;`
      )
      .replace(
        '#include <dithering_fragment>',
        `
        // 局部聚光凸显 + 切幕流金扫光 Shader
        float distToFocus = length(vRelicWorldPos - uFocusCenter);
        float inFocus = 1.0 - smoothstep(uFocusRadius * 0.55, uFocusRadius * 1.28, distToFocus);
        float dimFactor = mix(1.0, mix(0.56, 1.10, inFocus), uFocusEnabled);
        gl_FragColor.rgb *= dimFactor;

        // 切幕瞬间沿焦点半径向外扩散的温暖鎏金光环
        float ringDist = abs(distToFocus - (1.0 - uSweep) * uFocusRadius * 1.35);
        float sweepBand = smoothstep(0.16, 0.0, ringDist) * uSweep * 0.42;
        vec3 goldTint = vec3(0.92, 0.74, 0.40);
        gl_FragColor.rgb += goldTint * sweepBand;

        // 焦点区极细腻微呼吸提亮
        float breath = (0.5 + 0.5 * sin(uTime * 2.2)) * 0.045 * inFocus * uFocusEnabled;
        gl_FragColor.rgb += goldTint * breath;

        #include <dithering_fragment>`
      );
  };
  material.needsUpdate = true;
}

// ==================== 模型加载与缓存 ====================
const loader = new GLTFLoader();
const loadedModels = new Map();
const loadingModels = new Map();
let activeModelGroup = null;
let activeLidMesh = null;
let activeBodyMesh = null;
let lidBasePos = new THREE.Vector3();

// 当前电影运镜插值目标
const animTarget = {
  camPos: new THREE.Vector3(0.95, 1.38, 4.35),
  camLook: new THREE.Vector3(0.42, 1.18, 0.0),
  fov: 33,
  rotY: -0.35,
  tiltZ: 0.03,
  lidLift: 0.0,
  lidScale: 1.0,
  focusEnabled: 0.0,
  focusCenter: new THREE.Vector3(0, 1.2, 0),
  focusRadius: 2.0,
};

const animCurrent = {
  rotY: -0.35,
  tiltZ: 0.03,
  lidLift: 0.0,
  lidScale: 1.0,
  lidSpin: 0.0,
};

function loadRelicModel(relicId) {
  if (loadedModels.has(relicId)) return Promise.resolve(loadedModels.get(relicId));
  if (loadingModels.has(relicId)) return loadingModels.get(relicId);

  // 同一文物的并发请求共用加载过程；失败后移除记录，允许重新点击重试。
  const pending = buildRelicModel(relicId).finally(() => loadingModels.delete(relicId));
  loadingModels.set(relicId, pending);
  return pending;
}

async function buildRelicModel(relicId) {
  const cfg = RELICS[relicId];

  const loadOne = (url) =>
    new Promise((resolve, reject) => {
      loader.load(url, resolve, undefined, reject);
    });

  let gltf;
  try {
    gltf = await loadOne(cfg.modelUrl);
  } catch {
    gltf = await loadOne(cfg.fallbackUrl);
  }

  const group = new THREE.Group();
  const root = gltf.scene;

  let lidMesh = null;
  let bodyMesh = null;
  root.traverse((obj) => {
    if (obj.isMesh) {
      if (obj.name.toLowerCase().includes('lid')) lidMesh = obj;
      else if (obj.name.toLowerCase().includes('body')) bodyMesh = obj;
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      mats.forEach((m) => attachMuseumShader(m));
    }
  });

  // 如果加载的是未处理的原始回退模型，自动归一化
  const box = new THREE.Box3().setFromObject(root);
  const size = box.getSize(new THREE.Vector3());
  const maxDim = Math.max(size.x, size.y, size.z);
  if (maxDim > 10) {
    const center = box.getCenter(new THREE.Vector3());
    const s = 2.4 / maxDim;
    root.position.sub(center).multiplyScalar(s);
    root.scale.setScalar(s);
  }

  group.add(root);
  const record = { group, lidMesh, bodyMesh, lidBasePos: lidMesh ? lidMesh.position.clone() : new THREE.Vector3() };
  loadedModels.set(relicId, record);
  return record;
}

// ==================== 切换文物与电影分镜 ====================
async function selectRelic(relicId, chapterIdx = 0) {
  const cfg = RELICS[relicId];
  if (!cfg) return;

  const version = ++relicSelectionVersion;
  relicLoading = true;
  hudModeStatus.textContent = '正在加载文物…';
  if (relicLoadErrorToast && modeToastEl.textContent === relicLoadErrorToast) {
    clearTimeout(toastTimer);
    modeToastEl.classList.remove('visible');
  }
  relicLoadErrorToast = null;

  let rec;
  try {
    rec = await loadRelicModel(relicId);
  } catch (error) {
    // 旧请求失败不得覆盖最新选择的状态。
    if (version !== relicSelectionVersion) return;
    relicLoading = false;
    hudModeStatus.textContent = activeModelGroup
      ? (state.userFreeOrbit ? '自由 360° 细察中' : state.gazeMode ? '视线凝视联动中' : '电影运镜中')
      : '模型加载失败 · 请重试';
    relicLoadErrorToast = `${cfg.name}加载失败，请再次点击该文物重试。`;
    showModeToast(relicLoadErrorToast, 6000);
    console.error('文物模型加载失败:', relicId, error);
    return;
  }
  if (version !== relicSelectionVersion) return;

  // 只有最新请求可一次性更新文物、模型、章节和控件。
  // 加载期间保留上一次成功展陈，避免模型与介绍错配。
  relicLoading = false;
  state.relicId = relicId;
  state.manualExplode = false;
  btnExplode.classList.remove('active');

  document.querySelectorAll('.relic-pill').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.relic === relicId);
  });

  document.getElementById('folio-era').textContent = cfg.era;
  document.getElementById('folio-reg').textContent = cfg.registration;
  btnExplode.style.display = cfg.hasExplodableLid ? 'inline-flex' : 'none';

  // 构建右侧章节竖轨圆点
  const dotsWrap = document.getElementById('chapter-dots');
  dotsWrap.innerHTML = '';
  cfg.chapters.forEach((ch, idx) => {
    const b = document.createElement('button');
    b.className = 'rail-dot';
    b.dataset.label = ch.shortLabel;
    b.setAttribute('aria-label', ch.shortLabel);
    b.addEventListener('click', () => goToChapter(idx));
    dotsWrap.appendChild(b);
  });

  // 切换三维模型（不再在更新控件与场景之间等待加载）
  while (relicRoot.children.length) relicRoot.remove(relicRoot.children[0]);
  activeModelGroup = rec.group;
  activeLidMesh = rec.lidMesh;
  activeBodyMesh = rec.bodyMesh;
  lidBasePos.copy(rec.lidBasePos);
  relicRoot.add(activeModelGroup);

  // 调整接触阴影位置
  shadowPlane.position.y = relicId === 'hulu' ? -0.02 : -0.58;
  shadowPlane.scale.set(relicId === 'hulu' ? 0.92 : 1.35, relicId === 'hulu' ? 0.92 : 0.45, 1);

  hoveredPinZone = null;
  dwellTargetChapter = null;
  gazeRing.style.strokeDashoffset = '113.1';
  rebuildGazePins();
  goToChapter(chapterIdx, true);
}

function goToChapter(idx, instant = false) {
  const cfg = RELICS[state.relicId];
  const clamped = Math.max(0, Math.min(cfg.chapters.length - 1, idx));
  state.chapterIdx = clamped;
  state.userFreeOrbit = false;
  if (!relicLoading && activeModelGroup) {
    hudModeStatus.textContent = state.gazeMode ? '视线凝视联动中' : '电影运镜中';
  }

  const ch = cfg.chapters[clamped];

  // 触发扫光脉冲
  state.transitionSweep = 1.0;

  // 更新电影运镜目标
  animTarget.camPos.set(...ch.camera.pos);
  animTarget.camLook.set(...ch.camera.target);
  animTarget.fov = ch.camera.fov;
  animTarget.rotY = ch.relicTransform.rotY;
  animTarget.tiltZ = ch.relicTransform.tiltZ;
  animTarget.lidLift = state.manualExplode ? 0.34 : ch.lidLift;
  animTarget.lidScale = state.manualExplode ? 1.12 : ch.lidScale;
  animTarget.focusEnabled = ch.focusGlow.enabled ? 1.0 : 0.0;
  animTarget.focusCenter.set(...ch.focusGlow.center);
  animTarget.focusRadius = ch.focusGlow.radius;

  // 纵向展开天回医简真迹长卷：每一幕（01->02->03->04）平滑推卷展示不同段落古简文字，
  // 而背景纸色（天回宣纸 / 天回淡黄 / 暗夜展柜）完全交由右上角按钮手动控制，不再擅自变色！
  if (bgScrollTrack) {
    bgScrollTrack.style.transform = `translate3d(0, ${-clamped * 100}vh, 0)`;
  }

  // 更新右侧圆点
  document.querySelectorAll('.rail-dot').forEach((d, i) => d.classList.toggle('active', i === clamped));

  // 三拍电影级转场编排：
  // 第 1 拍：先柔和收起旧引线与旧卡片，避免镜头旋转途中折线跨屏乱甩
  if (panelSwapTimer) clearTimeout(panelSwapTimer);
  if (calloutRevealTimer) clearTimeout(calloutRevealTimer);
  calloutState.ready = false;
  calloutState.drawProgress = 0;
  calloutState.smoothInit = false;
  calloutSvg.classList.remove('visible');

  const applyText = () => {
    // 在完全不可见状态下瞬间定位到目标侧，彻底消除 left:auto <-> right:auto 瞬移卡顿
    storyPanel.classList.add('no-transition');
    storyPanel.classList.remove('pos-left', 'pos-right');
    storyPanel.classList.add(ch.panelSide === 'left' ? 'pos-left' : 'pos-right');

    document.getElementById('chapter-badge').textContent = ch.badge;
    document.getElementById('chapter-counter').textContent = `0${clamped + 1} / 0${cfg.chapters.length}`;
    document.getElementById('chapter-title').textContent = ch.title;
    document.getElementById('chapter-lead').textContent = ch.lead;
    document.getElementById('chapter-body').textContent = ch.body;
    document.getElementById('chapter-citation').textContent = ch.citation || '';

    // 热词反向联动标签
    const tagsEl = document.getElementById('chapter-tags');
    tagsEl.innerHTML = '';
    (ch.tags || []).forEach((t) => {
      const btn = document.createElement('button');
      btn.className = 'hotspot-tag';
      btn.textContent = t.text;
      btn.addEventListener('click', () => {
        if (t.switchRelic) selectRelic(t.switchRelic, 0);
        else if (typeof t.targetChapter === 'number') goToChapter(t.targetChapter);
      });
      tagsEl.appendChild(btn);
    });

    // 馆藏档案参数（仅在全景幕展示）
    const specsEl = document.getElementById('relic-specs');
    specsEl.innerHTML = '';
    if (ch.showSpecs) {
      cfg.specs.forEach(([k, v]) => {
        const div = document.createElement('div');
        div.className = 'spec-item';
        div.innerHTML = `<dt>${k}</dt><dd>${v}</dd>`;
        specsEl.appendChild(div);
      });
    }

    // 单次测量并缓存卡片最终停靠锚点（渲染循环内彻底告别 getBoundingClientRect，杜绝 60fps 重排卡顿！）
    measureCachedPanelAnchor(ch.panelSide);
    // 强制提交隐形起始位，然后恢复平滑过渡并优雅浮现
    void storyPanel.offsetWidth;
    storyPanel.classList.remove('no-transition');
    requestAnimationFrame(() => {
      storyPanel.classList.remove('sweeping');
    });

    // 第 3 拍：待镜头旋转大半落稳、卡片已浮现时，流金引线从 3D 锚点一笔描出连向卡片！
    if (ch.anchor3D) {
      calloutRevealTimer = setTimeout(() => {
        if (state.chapterIdx === clamped && !state.userFreeOrbit) {
          calloutState.ready = true;
          calloutState.drawProgress = 0;
          calloutState.smoothInit = false;
        }
      }, instant ? 260 : 320);
    }
  };

  if (instant) {
    storyPanel.classList.add('sweeping');
    applyText();
  } else {
    storyPanel.classList.add('sweeping');
    panelSwapTimer = setTimeout(applyText, 240);
  }
}

// ==================== 3D -> 2D 零重排阻尼 SVG 流金描出引线 ====================
let panelSwapTimer = null;
let calloutRevealTimer = null;
const cachedPanelAnchor = { x: 0, y: 0, side: 'right' };
const calloutState = {
  ready: false,
  drawProgress: 0, // 0 -> 1 一笔流金描出进度
  smoothInit: false,
  ax: 0,
  ay: 0,
};

function measureCachedPanelAnchor(panelSide) {
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const cardW = Math.min(410, vw * 0.34);
  const cardH = storyPanel.offsetHeight || 300;
  const topY = (vh - cardH) * 0.5;
  cachedPanelAnchor.side = panelSide;
  cachedPanelAnchor.x = panelSide === 'right' ? vw - 84 - cardW - 6 : 84 + cardW + 6;
  cachedPanelAnchor.y = topY + 54;
}

const _projVec = new THREE.Vector3();
function updateCalloutLine(dt) {
  const cfg = RELICS[state.relicId];
  const ch = cfg.chapters[state.chapterIdx];
  if (!state.entered || state.userFreeOrbit || !ch.anchor3D || !activeModelGroup || !calloutState.ready) {
    calloutSvg.classList.remove('visible');
    return;
  }

  _projVec.set(...ch.anchor3D);
  if (ch.key === 'lid' && activeLidMesh) {
    _projVec.y += animCurrent.lidLift * 0.72;
  }
  relicRoot.localToWorld(_projVec);
  _projVec.project(camera);

  if (_projVec.z > 1) {
    calloutSvg.classList.remove('visible');
    return;
  }

  const rawAx = (_projVec.x * 0.5 + 0.5) * window.innerWidth;
  const rawAy = (-_projVec.y * 0.5 + 0.5) * window.innerHeight;

  // 2D 屏幕坐标丝滑阻尼滤波，彻底消除高频微颤
  if (!calloutState.smoothInit) {
    calloutState.ax = rawAx;
    calloutState.ay = rawAy;
    calloutState.smoothInit = true;
  } else {
    const k = 1 - Math.exp(-16 * dt);
    calloutState.ax += (rawAx - calloutState.ax) * k;
    calloutState.ay += (rawAy - calloutState.ay) * k;
  }

  const ax = calloutState.ax;
  const ay = calloutState.ay;
  const isRight = ch.panelSide === 'right';
  const targetX = cachedPanelAnchor.x;
  const targetY = cachedPanelAnchor.y;
  const elbowX = isRight
    ? Math.min(targetX - 38, (ax + targetX) * 0.54)
    : Math.max(targetX + 38, (ax + targetX) * 0.54);

  // 流金描出动画进度 (easeOutCubic)
  calloutState.drawProgress = Math.min(1, calloutState.drawProgress + dt * 2.1);
  const eased = 1 - Math.pow(1 - calloutState.drawProgress, 3);

  const seg1 = Math.hypot(elbowX - ax, targetY - ay);
  const seg2 = Math.abs(targetX - elbowX);
  const totalLen = Math.max(1, seg1 + seg2);

  calloutDot.setAttribute('cx', ax.toFixed(2));
  calloutDot.setAttribute('cy', ay.toFixed(2));
  calloutPulse.setAttribute('cx', ax.toFixed(2));
  calloutPulse.setAttribute('cy', ay.toFixed(2));
  calloutPath.setAttribute(
    'd',
    `M ${ax.toFixed(2)} ${ay.toFixed(2)} L ${elbowX.toFixed(2)} ${targetY.toFixed(2)} L ${targetX.toFixed(2)} ${targetY.toFixed(2)}`
  );
  calloutPath.style.strokeDasharray = `${totalLen.toFixed(1)}`;
  calloutPath.style.strokeDashoffset = `${(totalLen * (1 - eased)).toFixed(1)}`;
  calloutSvg.classList.add('visible');
}

// ==================== 视线凝视（Gaze / Dwell）射线检测 + 脉冲热点 ====================
const raycaster = new THREE.Raycaster();
const pointerNDC = new THREE.Vector2(0, 0);
let pointerClient = { x: window.innerWidth * 0.5, y: window.innerHeight * 0.5 };
let dwellTargetChapter = null;
let dwellStartMs = 0;
let hoveredPinZone = null;
const DWELL_MS = 550;

// 两件文物的可凝视空间热点（投影到屏幕显示脉冲锚点，悬停锚点或直接悬停对应 3D 区域皆可触发）
const GAZE_PINS = {
  hulu: [
    { label: '黄杨木盖', chapterIdx: 1, pos: [0.02, 2.15, 0.18] },
    { label: '束腰星斑', chapterIdx: 2, pos: [0.0, 0.96, 0.34] },
    { label: '全景定场', chapterIdx: 0, pos: [0.0, 0.36, 0.52] },
  ],
  yashua: [
    { label: '十二植毛孔', chapterIdx: 1, pos: [-1.14, 0.08, 0.08] },
    { label: '千年骨沁', chapterIdx: 2, pos: [0.18, 0.06, 0.08] },
    { label: '全景定场', chapterIdx: 0, pos: [0.95, 0.05, 0.08] },
  ],
};
let activeGazePinEls = [];

function rebuildGazePins() {
  gazeHotspotsEl.innerHTML = '';
  activeGazePinEls = [];
  if (!state.gazeMode || !state.entered) return;
  const pins = GAZE_PINS[state.relicId] || [];
  pins.forEach((pin) => {
    const el = document.createElement('button');
    el.className = 'gaze-pin';
    el.type = 'button';
    el.innerHTML = `<span class="gaze-pin-dot"></span><span>${pin.label}</span>`;
    el.addEventListener('mouseenter', () => { hoveredPinZone = pin; });
    el.addEventListener('mouseleave', () => { if (hoveredPinZone === pin) hoveredPinZone = null; });
    el.addEventListener('click', () => {
      hoveredPinZone = null;
      goToChapter(pin.chapterIdx);
    });
    gazeHotspotsEl.appendChild(el);
    activeGazePinEls.push({ el, pin });
  });
}

const _pinProj = new THREE.Vector3();
function updateGazePinsPosition() {
  if (!state.gazeMode || !state.entered || !activeModelGroup || !activeGazePinEls.length) return;
  activeGazePinEls.forEach(({ el, pin }) => {
    if (pin.chapterIdx === state.chapterIdx) {
      el.style.display = 'none';
      pin._visible = false;
      return;
    }
    _pinProj.set(...pin.pos);
    if (pin.chapterIdx === 1 && state.relicId === 'hulu' && activeLidMesh) {
      _pinProj.y += animCurrent.lidLift * 0.72;
    }
    relicRoot.localToWorld(_pinProj);
    _pinProj.project(camera);
    if (_pinProj.z > 1) {
      el.style.display = 'none';
      pin._visible = false;
      return;
    }
    const sx = (_pinProj.x * 0.5 + 0.5) * window.innerWidth;
    const sy = (-_pinProj.y * 0.5 + 0.5) * window.innerHeight;
    el.style.display = 'inline-flex';
    el.style.left = `${sx.toFixed(1)}px`;
    el.style.top = `${sy.toFixed(1)}px`;
    pin._sx = sx;
    pin._sy = sy;
    pin._visible = true;
    el.classList.toggle('dwell-active', dwellTargetChapter === pin.chapterIdx);
  });
}

storyPanel.addEventListener('mouseenter', () => { state.pointerOverPanel = true; });
storyPanel.addEventListener('mouseleave', () => { state.pointerOverPanel = false; });

window.addEventListener('pointermove', (e) => {
  pointerClient.x = e.clientX;
  pointerClient.y = e.clientY;
  pointerNDC.x = (e.clientX / window.innerWidth) * 2 - 1;
  pointerNDC.y = -(e.clientY / window.innerHeight) * 2 + 1;

  // 保留极克制的自然微呼吸景深感
  state.parallaxOffset.x = pointerNDC.x * 0.06;
  state.parallaxOffset.y = pointerNDC.y * 0.04;

  if (state.gazeMode) {
    gazeReticle.style.left = `${e.clientX}px`;
    gazeReticle.style.top = `${e.clientY}px`;
  }
});

function updateGazeDwell(nowMs) {
  updateGazePinsPosition();

  if (!state.gazeMode || !state.entered || !activeModelGroup) {
    gazeReticle.classList.add('hidden');
    dwellTargetChapter = null;
    return;
  }

  // 光标移入右侧/左侧策展文字卡时锁定阅读，避免误触切幕
  if (state.pointerOverPanel) {
    gazeReticle.classList.add('hidden');
    dwellTargetChapter = null;
    return;
  }

  // 凝视模式开启时，准星环始终柔和跟随光标，提供明确即时的状态反馈
  gazeReticle.style.left = `${pointerClient.x}px`;
  gazeReticle.style.top = `${pointerClient.y}px`;
  gazeReticle.classList.remove('hidden');

  let matched = hoveredPinZone && hoveredPinZone.chapterIdx !== state.chapterIdx ? hoveredPinZone : null;

  // 若鼠标靠近任意脉冲锚点（半径 54px 内），直接锁定该热点，不因微动丢失悬停
  if (!matched && activeGazePinEls.length) {
    for (const { pin } of activeGazePinEls) {
      if (pin._visible && pin.chapterIdx !== state.chapterIdx) {
        if (Math.hypot(pointerClient.x - pin._sx, pointerClient.y - pin._sy) <= 54) {
          matched = pin;
          break;
        }
      }
    }
  }

  // 若未直接悬停在脉冲胶囊上，则每 2 帧做一次精准 3D 射线检测
  if (!matched && frameCount % 2 === 0) {
    raycaster.setFromCamera(pointerNDC, camera);
    const hits = raycaster.intersectObject(activeModelGroup, true);
    if (hits.length) {
      const localPt = relicRoot.worldToLocal(hits[0].point.clone());
      const cfg = RELICS[state.relicId];
      for (const z of cfg.hitZones) {
        const okY = z.yMin === undefined || (localPt.y >= z.yMin && localPt.y <= z.yMax);
        const okX = z.xMin === undefined || (localPt.x >= z.xMin && localPt.x <= z.xMax);
        if (okY && okX && z.chapterIdx !== state.chapterIdx) {
          matched = z;
          break;
        }
      }
    }
  } else if (!matched && dwellTargetChapter !== null && frameCount % 2 === 1) {
    // 奇数帧沿用上一帧检测结果，防止闪烁
    const cfg = RELICS[state.relicId];
    matched = cfg.hitZones.find((z) => z.chapterIdx === dwellTargetChapter) || null;
  }

  if (!matched) {
    gazeReticle.classList.add('idle');
    gazeRing.style.strokeDashoffset = '113.1';
    gazeLabel.textContent = '';
    dwellTargetChapter = null;
    return;
  }

  gazeReticle.classList.remove('idle');
  gazeLabel.textContent = `凝视聚焦 · ${matched.label}`;
  if (dwellTargetChapter !== matched.chapterIdx) {
    dwellTargetChapter = matched.chapterIdx;
    dwellStartMs = nowMs;
  }
  const ratio = Math.min(1, (nowMs - dwellStartMs) / DWELL_MS);
  gazeRing.style.strokeDashoffset = (113.1 * (1 - ratio)).toFixed(1);
  if (ratio >= 1) {
    const targetIdx = matched.chapterIdx;
    dwellTargetChapter = null;
    hoveredPinZone = null;
    gazeRing.style.strokeDashoffset = '113.1';
    goToChapter(targetIdx);
  }
}

// ==================== 事件绑定：启卷、滚轮、方向键、工具栏 ====================
function dismissHero() {
  if (state.entered) return;
  state.entered = true;
  heroCurtain.classList.add('dismissed');
  goToChapter(0, true);
}

document.getElementById('btn-enter').addEventListener('click', dismissHero);

window.addEventListener(
  'wheel',
  (e) => {
    if (!state.entered) {
      if (e.deltaY > 15) dismissHero();
      return;
    }
    const now = performance.now();
    if (now < state.wheelLockUntil) return;
    if (Math.abs(e.deltaY) < 18) return;
    state.wheelLockUntil = now + 520;
    const dir = e.deltaY > 0 ? 1 : -1;
    const cfg = RELICS[state.relicId];
    const next = state.chapterIdx + dir;
    if (next >= 0 && next < cfg.chapters.length) {
      goToChapter(next);
    }
  },
  { passive: true }
);

window.addEventListener('keydown', (e) => {
  if (!state.entered && (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown' || e.key === 'ArrowRight')) {
    dismissHero();
    return;
  }
  if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
    goToChapter(state.chapterIdx + 1);
  } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
    goToChapter(state.chapterIdx - 1);
  }
});

document.getElementById('btn-prev').addEventListener('click', () => goToChapter(state.chapterIdx - 1));
document.getElementById('btn-next').addEventListener('click', () => goToChapter(state.chapterIdx + 1));

document.querySelectorAll('.relic-pill').forEach((btn) => {
  btn.addEventListener('click', () => {
    dismissHero();
    selectRelic(btn.dataset.relic, 0);
  });
});

document.getElementById('btn-theme').addEventListener('click', () => {
  state.themeIdx = (state.themeIdx + 1) % THEMES.length;
  const th = THEMES[state.themeIdx];
  document.body.dataset.theme = th.id;
  document.getElementById('theme-text').textContent = th.label;
});

document.getElementById('btn-gaze').addEventListener('click', (e) => {
  dismissHero();
  state.gazeMode = !state.gazeMode;
  e.currentTarget.classList.toggle('active', state.gazeMode);
  if (!relicLoading && activeModelGroup) {
    hudModeStatus.textContent = state.gazeMode ? '视线凝视联动中（悬停光点或部位 0.55 秒触发）' : '电影运镜中';
  }
  rebuildGazePins();
  if (state.gazeMode) {
    showModeToast('◎ 凝视感应已开启：将光标停留在文物发光热点或对应部位 0.55 秒，无需点击即可自动凸出聚焦！', 4600);
  } else {
    gazeReticle.classList.add('hidden');
    showModeToast('已关闭凝视感应', 1600);
  }
});

btnExplode.addEventListener('click', () => {
  state.manualExplode = !state.manualExplode;
  btnExplode.classList.toggle('active', state.manualExplode);
  const ch = RELICS[state.relicId].chapters[state.chapterIdx];
  animTarget.lidLift = state.manualExplode ? 0.42 : ch.lidLift;
  animTarget.lidScale = state.manualExplode ? 1.06 : ch.lidScale;
  state.transitionSweep = 0.8;
});

document.getElementById('btn-reset-cam').addEventListener('click', () => {
  goToChapter(state.chapterIdx);
});

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
  const ch = RELICS[state.relicId].chapters[state.chapterIdx];
  if (ch) measureCachedPanelAnchor(ch.panelSide);
});

// 暴露简洁测试/自动化接口（便于截图验收）
window.__EXHIBITION__ = {
  dismissHero,
  selectRelic,
  goToChapter,
  setTheme: (id) => {
    const idx = THEMES.findIndex((t) => t.id === id);
    if (idx >= 0) {
      state.themeIdx = idx;
      document.getElementById('theme-text').textContent = THEMES[idx].label;
    }
    document.body.dataset.theme = id;
  },
};

// ==================== 主渲染循环 ====================
const clock = new THREE.Clock();
let frameCount = 0;

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.05);
  const elapsed = clock.getElapsedTime();
  const damp = 1 - Math.exp(-4.2 * dt);

  frameCount++;
  state.smoothParallax.x += (state.parallaxOffset.x - state.smoothParallax.x) * damp;
  state.smoothParallax.y += (state.parallaxOffset.y - state.smoothParallax.y) * damp;

  // 电影级相机阻尼运镜（附带微呼吸感与离轴视差）
  if (!state.userFreeOrbit) {
    const breathX = Math.sin(elapsed * 0.55) * 0.04;
    const breathY = Math.cos(elapsed * 0.42) * 0.025;
    const targetCam = animTarget.camPos
      .clone()
      .add(new THREE.Vector3(breathX + state.smoothParallax.x, breathY + state.smoothParallax.y, 0));

    camera.position.lerp(targetCam, damp);
    controls.target.lerp(animTarget.camLook, damp);
    camera.fov += (animTarget.fov - camera.fov) * damp;
    camera.updateProjectionMatrix();
  }
  controls.update();

  // 文物优雅微旋与部件物理凸出（Blender 拆分出的黄杨木盖 hulu_lid！）
  if (activeModelGroup) {
    animCurrent.rotY += (animTarget.rotY - animCurrent.rotY) * damp;
    animCurrent.tiltZ += (animTarget.tiltZ - animCurrent.tiltZ) * damp;
    const idleFloatY = Math.sin(elapsed * 1.1) * 0.022;
    const idleSpin = state.chapterIdx === 0 && !state.userFreeOrbit ? Math.sin(elapsed * 0.35) * 0.18 : 0;

    relicRoot.rotation.y = animCurrent.rotY + idleSpin;
    relicRoot.rotation.z = animCurrent.tiltZ;
    relicRoot.position.y = idleFloatY;

    if (activeLidMesh) {
      animCurrent.lidLift += (animTarget.lidLift - animCurrent.lidLift) * damp;
      animCurrent.lidScale += (animTarget.lidScale - animCurrent.lidScale) * damp;
      activeLidMesh.position.y = lidBasePos.y + animCurrent.lidLift;
      activeLidMesh.scale.setScalar(animCurrent.lidScale);
      // 当盖子悬浮凸出时，盖子缓慢原地旋展雕叶四面细节！
      if (animCurrent.lidLift > 0.05) {
        animCurrent.lidSpin += dt * 0.45;
      } else {
        animCurrent.lidSpin *= 1 - damp;
      }
      activeLidMesh.rotation.y = animCurrent.lidSpin;
    }
  }

  // 更新 GLSL 聚光与流金扫光 Uniforms
  state.transitionSweep = Math.max(0, state.transitionSweep - dt * 1.15);
  shaderUniforms.uSweep.value = state.transitionSweep;
  shaderUniforms.uTime.value = elapsed;
  shaderUniforms.uFocusEnabled.value += (animTarget.focusEnabled - shaderUniforms.uFocusEnabled.value) * damp;
  shaderUniforms.uFocusCenter.value.lerp(animTarget.focusCenter, damp);
  shaderUniforms.uFocusRadius.value += (animTarget.focusRadius - shaderUniforms.uFocusRadius.value) * damp;

  updateCalloutLine(dt);
  updateGazeDwell(performance.now());

  renderer.render(scene, camera);
}

// 启动初始化
selectRelic('hulu', 0);
animate();
