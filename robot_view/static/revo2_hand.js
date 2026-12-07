// BrainCo Revo 2 灵巧手（右手）3D 渲染模块，直接挂到 R1 的 right_wrist_roll_link Group 上。
//
// 坐标系（right_wrist_roll_link 局部坐标，单位：米）：
//   +X  前臂 → 指尖（腕关节原点在 x = 0，原装前臂筒到 x ≈ 0.085，之后接灵巧手）
//   +Y  掌心朝向（站姿 / 零位时朝向机器人身体内侧；手指弯曲绕 +Z 轴正转，+X 卷向 +Y）
//   +Z  大拇指一侧（四指沿 Z 从食指 +Z 排到小指 -Z）
//
// 6 个手指位置顺序与 SDK / model_output/hand/config.py 一致（归一化 0 = 张开，1000 = 弯曲）：
//   [0] 拇指尖部 Flex   [1] 拇指根部 Aux   [2] 食指   [3] 中指   [4] 无名指   [5] 小指
// 电机默认最大速度取自 Revo 2 文档（度/秒）：[145, 150, 130, 130, 130, 130]，最大角度 [59, 90, 81, 81, 81, 81]。
import * as THREE from 'three';

const DEG = Math.PI / 180;
// 文档默认的最大角度和最大速度 → 换算成"归一化单位 / 秒"（满速 1000 时）
const MAX_ANGLE_DEG = [59, 90, 81, 81, 81, 81];
const MAX_SPEED_DEG_S = [145, 150, 130, 130, 130, 130];
const MAX_NORM_PER_S = MAX_SPEED_DEG_S.map((v, i) => (v / MAX_ANGLE_DEG[i]) * 1000);

function box(w, h, d, mat) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
  m.castShadow = true;
  m.receiveShadow = true;
  return m;
}

function cylX(r1, r2, len, mat, seg = 20) {
  const geo = new THREE.CylinderGeometry(r1, r2, len, seg);
  geo.rotateZ(-Math.PI / 2); // Cylinder 默认沿 Y，转成沿 X
  const m = new THREE.Mesh(geo, mat);
  m.castShadow = true;
  m.receiveShadow = true;
  return m;
}

function cylZ(r, len, mat, seg = 16) {
  const geo = new THREE.CylinderGeometry(r, r, len, seg);
  geo.rotateX(Math.PI / 2); // 转成沿 Z（关节轴方向）
  const m = new THREE.Mesh(geo, mat);
  m.castShadow = true;
  m.receiveShadow = true;
  return m;
}

// 造一根两节手指（近节 + 远节连动），铰链原点在 (0,0,0)，手指沿 +X 伸出，绕 +Z 正转卷向 +Y 掌心
function makeFinger(len1, len2, radius, mats) {
  const base = new THREE.Group();
  base.add(cylZ(radius * 1.08, radius * 2.1, mats.joint));

  // 近节指骨
  const p1 = box(len1, radius * 1.85, radius * 1.85, mats.shell);
  p1.position.x = len1 / 2;
  base.add(p1);
  // 掌侧指肚垫
  const pad1 = box(len1 * 0.72, radius * 0.35, radius * 1.45, mats.pad);
  pad1.position.set(len1 * 0.52, radius * 0.9, 0);
  base.add(pad1);

  // 远节铰链
  const mid = new THREE.Group();
  mid.position.x = len1;
  mid.add(cylZ(radius * 0.92, radius * 1.85, mats.joint));
  const p2 = box(len2 * 0.85, radius * 1.6, radius * 1.65, mats.shell);
  p2.position.x = len2 * 0.42;
  mid.add(p2);
  // 指尖圆头
  const tip = new THREE.Mesh(new THREE.SphereGeometry(radius * 0.82, 14, 12), mats.pad);
  tip.position.x = len2 * 0.88;
  tip.castShadow = true;
  mid.add(tip);

  base.add(mid);
  return { base, mid };
}

/**
 * 把 Revo 2 灵巧手装到 R1 的 right_wrist_roll_link Group 上。
 * replaceEnd=true 时隐藏 R1 原装的假手/圆球网格，换成前臂衔接筒 + 灵巧手本体。
 */
export function attachRevo2Hand(wristGroup, { replaceEnd = true, initialPositions = [400, 0, 500, 500, 500, 500] } = {}) {
  if (replaceEnd) {
    wristGroup.children.forEach((child) => { child.visible = false; });
  }

  const mats = {
    forearm: new THREE.MeshStandardMaterial({ color: 0xc9d1ee, roughness: 0.55, metalness: 0.15 }), // 与 R1 机身同色
    flange:  new THREE.MeshStandardMaterial({ color: 0x3b4252, roughness: 0.4,  metalness: 0.55 }),
    shell:   new THREE.MeshStandardMaterial({ color: 0x22262e, roughness: 0.45, metalness: 0.25 }),
    pad:     new THREE.MeshStandardMaterial({ color: 0x4c566a, roughness: 0.75, metalness: 0.05 }),
    joint:   new THREE.MeshStandardMaterial({ color: 0x7b869a, roughness: 0.35, metalness: 0.65 }),
    led:     new THREE.MeshStandardMaterial({ color: 0x22c55e, emissive: 0x16a34a, emissiveIntensity: 1.4, roughness: 0.3 }),
  };

  const root = new THREE.Group();
  root.name = 'revo2_right_hand';
  wristGroup.add(root);

  // 1) 前臂衔接筒（保留 R1 腕关节到安装法兰的 8.2 cm）
  if (replaceEnd) {
    const arm = cylX(0.030, 0.026, 0.082, mats.forearm, 24);
    arm.position.x = 0.041;
    root.add(arm);
  }

  // 2) Revo 2 手腕安装法兰 + 底座
  const flange = cylX(0.027, 0.024, 0.018, mats.flange, 24);
  flange.position.x = 0.091;
  root.add(flange);

  // 3) 掌体（长 7.8 cm，厚 2.6 cm，宽 7.4 cm）
  const palm = box(0.078, 0.026, 0.074, mats.shell);
  palm.position.set(0.139, 0.0, 0.0);
  root.add(palm);

  // 掌心浅色硅胶垫（+Y 面）
  const palmPad = box(0.058, 0.004, 0.058, mats.pad);
  palmPad.position.set(0.143, 0.013, 0.0);
  root.add(palmPad);

  // 掌背状态指示灯条（-Y 面，绿灯常亮 = 正常工作）
  const led = box(0.018, 0.003, 0.005, mats.led);
  led.position.set(0.125, -0.0135, 0.0);
  root.add(led);

  // 4) 四根手指：食指(2)、中指(3)、无名指(4)、小指(5)
  const fingerSpecs = [
    { name: 'index',  z:  0.027, len1: 0.036, len2: 0.030, r: 0.0076, splay:  0.05 },
    { name: 'middle', z:  0.009, len1: 0.040, len2: 0.033, r: 0.0078, splay:  0.01 },
    { name: 'ring',   z: -0.009, len1: 0.037, len2: 0.030, r: 0.0074, splay: -0.03 },
    { name: 'pinky',  z: -0.027, len1: 0.029, len2: 0.024, r: 0.0066, splay: -0.07 },
  ];
  const fingers = fingerSpecs.map((sp) => {
    const f = makeFinger(sp.len1, sp.len2, sp.r, mats);
    f.base.name = sp.name;
    f.base.position.set(0.178, 0.001, sp.z);
    f.splay = sp.splay;
    root.add(f.base);
    return f;
  });

  // 5) 大拇指：Aux（根部内收/外展）+ Flex（尖部屈伸）
  const thumbAux = new THREE.Group();
  thumbAux.name = 'thumb_aux';
  thumbAux.position.set(0.124, 0.010, 0.037);
  root.add(thumbAux);
  thumbAux.add(cylX(0.011, 0.011, 0.020, mats.joint, 16));

  // 拇指掌骨基座：向 +X / +Z 方向伸出（外展约 42°）
  const thumbFlex = new THREE.Group();
  thumbFlex.name = 'thumb_flex';
  thumbFlex.position.set(0.012, 0.004, 0.010);
  thumbAux.add(thumbFlex);

  const thumb = makeFinger(0.030, 0.026, 0.0086, mats);
  thumb.base.rotation.y = -0.58; // 初始朝 +X 和 +Z 之间（+X 转向 +Z 绕 -Y 轴）
  thumbFlex.add(thumb.base);

  // 状态：当前 6 轴位置 & 目标 6 轴位置（0..1000）
  const current = initialPositions.slice(0, 6);
  const target = initialPositions.slice(0, 6);
  let speed = 1000;

  function applyJoints() {
    const tFlex = current[0] / 1000;
    const tAux = current[1] / 1000;

    // 拇指 Aux：0 = 侧方外展，1 = 绕 -X 转 78° 对向掌心
    thumbAux.rotation.x = -(0.25 + tAux * 78 * DEG);
    // 拇指 Flex：向掌心弯曲（绕 +Z）
    thumbFlex.rotation.z = tFlex * 62 * DEG;
    thumb.mid.rotation.z = tFlex * 58 * DEG;

    // 四指：0 = 笔直张开，1 = 握拳卷进掌心
    for (let i = 0; i < 4; i++) {
      const u = current[i + 2] / 1000;
      const f = fingers[i];
      f.base.rotation.z = u * 88 * DEG;
      f.mid.rotation.z = u * 92 * DEG;
      // 手指张开时带一点自然微张（剪刀的 V 字更清晰），握拳时并拢
      f.base.rotation.y = -f.splay * (1 - u);
    }
  }

  applyJoints();

  return {
    root,
    current,
    target,
    setTarget(positions, spd = 1000) {
      for (let i = 0; i < 6; i++) target[i] = Math.max(0, Math.min(1000, positions[i]));
      speed = Math.max(1, Math.min(1000, spd));
    },
    setImmediate(positions) {
      for (let i = 0; i < 6; i++) {
        const v = Math.max(0, Math.min(1000, positions[i]));
        current[i] = target[i] = v;
      }
      applyJoints();
    },
    step(dt) {
      const scale = speed / 1000;
      let moved = false;
      for (let i = 0; i < 6; i++) {
        const diff = target[i] - current[i];
        if (Math.abs(diff) < 0.5) {
          current[i] = target[i];
          continue;
        }
        const maxStep = MAX_NORM_PER_S[i] * scale * dt;
        current[i] += Math.abs(diff) <= maxStep ? diff : Math.sign(diff) * maxStep;
        moved = true;
      }
      if (moved) applyJoints();
      return moved;
    },
  };
}
