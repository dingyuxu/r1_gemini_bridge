// Page-local visual animation, not an IK command for the simulator or hardware.
// All distances use the rendered robot's joint origins in metres. The virtual
// object stays upright, carried by a contact point on the articulated hand.
import * as THREE from 'three';

const V = THREE.Vector3, Q = THREE.Quaternion;
const smooth = THREE.MathUtils.smoothstep;
// Rendered hand calibration: pitch/yaw (rad), wrist offset from the prop
// centre in the yaw-aligned frame (mm), then six finger positions. Keep the
// pads on the outside of the cap, rim, bow, book edge, etc., not at the centre.
const grasps = {
  plant:  [.24, 0,   -175,-12,162,   775,590,300,361,330,285],
  cup:    [.21, 0,   -180,-11,135,  1000,554,155,190,165,145],
  bottle: [.28, 0,   -156,-11,184,   710,580,490,525,480,460],
  gift:   [.29, 0,   -157, -9,155,   516,660,530,595,510,530],
  eraser: [.33,-.29, -150,-12,123,   805,640,454,478,449,460],
  pen:    [.33,-.45, -146,-13,121,   596,639,600,605,570,565],
  ball:   [.21, 0,   -175,-10,122,   950,590,236,257,277,305],
  book:   [.46, .04, -217,-10,155.4, 570,540,420,265,395,410],
};

// MuJoCo replay controls the wrist and objects, not the display-only fingers.
// Limit the requested curl against the measured pen/eraser pose each frame;
// static angles would miss the changing wrist roll as it moves to the book.
export function applyReplayGrip(hand, grip, item) {
  const curl = [620,670,730,780,790,760];
  const set = value => hand.setImmediate(curl.map(v => v*value));
  if (!item || !grip) return set(0);
  item.updateWorldMatrix(true,false);
  const inverse = item.matrixWorld.clone().invert();
  const transform = new THREE.Matrix4(), point = new V();
  const half = new V(...item.userData.size).multiplyScalar(.5);
  const pen = item.userData.id === 'pen';
  function blocked(value) {
    set(value);
    hand.root.updateWorldMatrix(true,true);
    let hit = false;
    hand.root.traverseVisible(part => {
      if (!part.isMesh || hit) return;
      const vertices = part.geometry.attributes.position;
      transform.multiplyMatrices(inverse,part.matrixWorld);
      for (let i=0; i<vertices.count && !hit; i++) {
        const {x,y,z} = point.fromBufferAttribute(vertices,i).applyMatrix4(transform);
        if (Math.abs(x) > half.x+.001) continue;
        // Include the clip and the eraser's paper sleeve, not just the core.
        hit = pen ? Math.hypot(y,z) < half.z + (x > .20*half.x ? .002 : .001)
                  : Math.abs(y) < half.y+.001 && Math.abs(z) < half.z+.001;
      }
    });
    return hit;
  }
  if (!blocked(grip)) return;
  let low = 0, high = grip;
  for (let i=0; i<9; i++) {
    const mid = (low+high)/2;
    if (blocked(mid)) high = mid; else low = mid;
  }
  set(low);
}

// Preserve both leg lengths while the hips lower. Each mesh is a world-space
// sibling, so rotating a thigh also requires moving its other two joint frames.
function stancePose(pose, shift, bend, travel, stride) {
  const pelvis = pose.get('pelvis');
  const pivot = pelvis.p.clone().add(new V(.0325,0,-.090235));
  const lean = new Q().setFromAxisAngle(new V(0,1,0), 1.43*bend);
  const hipShift = shift.clone().add(new V(-.15*bend,0,-.315*bend));
  for (const [name,{node,p,q}] of pose) {
    if (name !== 'pelvis' && !/^(waist_roll|torso|head_|left_shoulder|left_elbow|left_wrist_roll|right_shoulder_pitch|right_shoulder_roll)/.test(name)) continue;
    node.position.copy(p).sub(pivot).applyQuaternion(lean).add(pivot).add(hipShift);
    node.quaternion.copy(lean).multiply(q);
  }
  for (const side of ['left','right']) {
    const joint = part => pose.get(`${side}_${part}_link`);
    const hip = joint('hip_pitch'), knee = joint('knee'), ankle = joint('ankle_pitch');
    // Alternate foot swings while stepping sideways. Keep both feet planted during release.
    if (stride) {
      const swing = (side === 'right' ? 1 : -1) * Math.sin(6*Math.PI*travel);
      const foot = stride.clone().multiplyScalar(-.037*swing);
      foot.z = .046*Math.max(0,swing);
      ankle.node.position.add(foot);
      joint('ankle_roll').node.position.add(foot);
    }
    const start = hip.p.clone().add(hipShift);
    const thigh = knee.p.clone().sub(hip.p), shin = ankle.p.clone().sub(knee.p);
    const line = ankle.node.position.clone().sub(start);
    const d = line.length(), a = thigh.length(), b = shin.length();
    const along = (a*a-b*b+d*d)/(2*d);
    line.normalize();
    const pole = thigh.clone().addScaledVector(line,-thigh.dot(line)).normalize();
    const next = line.multiplyScalar(along).addScaledVector(pole, Math.sqrt(Math.max(0,a*a-along*along)));
    const turn = new Q().setFromUnitVectors(thigh.normalize(),next.clone().normalize());
    for (const part of [hip,joint('hip_roll'),joint('hip_yaw')]) {
      part.node.position.copy(part.p).sub(hip.p).applyQuaternion(turn).add(start);
      part.node.quaternion.copy(turn).multiply(part.q);
    }
    knee.node.position.copy(start).add(next);
    knee.node.quaternion.setFromUnitVectors(shin.normalize(),ankle.node.position.clone().sub(knee.node.position).normalize()).multiply(knee.q);
  }
}

export function createPickup(groups, hand, item, trip = null) {
  const original = item.position.clone();
  const home = trip ? trip.desk : original;
  const [pitch,yaw,x,y,z,...grip] = grasps[item.userData.id];
  const offset = new V(x,y,z).multiplyScalar(.001).applyAxisAngle(new V(0,0,1),yaw);
  const grasp = new Q().setFromEuler(new THREE.Euler(-Math.PI/2,pitch,yaw,'ZYX'));
  const pose = new Map(groups.map(node => [node.name, {
    node, p:node.position.clone(), q:node.quaternion.clone(),
  }]));
  const shoulder = pose.get('right_shoulder_roll_link');
  const upper = pose.get('right_shoulder_yaw_link');
  const elbow = pose.get('right_elbow_link');
  const wrist = pose.get('right_wrist_roll_link');
  const head = pose.get('head_yaw_link');
  const arm = elbow.p.clone().sub(shoulder.p);
  const forearm = wrist.p.clone().sub(elbow.p).applyQuaternion(elbow.q.clone().invert());
  const a = arm.length(), b = forearm.length();
  const step = new V(Math.max(0, home.x-.455), home.y+offset.y-shoulder.p.y-.03, 0);

  // Floor transfers run the same continuous path backwards when returning to the desk.
  const duration = trip ? 9.15 : 6.8;
  const finish = trip && (trip.onFloor ? home : trip.floor);
  // Leave space behind the wrist for both links even at full hip flexion.
  const stance = trip && new V(trip.floor.x+offset.x-.318, trip.floor.y+.09, 0);
  function draw(seconds) {
    const t = trip ? (trip.onFloor ? duration-seconds : seconds) : Math.min(seconds,duration-seconds);
    const carry = trip ? smooth(t,2.73,4.65) : 0;
    const bend = trip ? smooth(t,4.65,6.16)*(1-smooth(t,6.53,7.60)) : 0;
    const approach = smooth(t,0,.95)*(1-smooth(t,7.73,duration));
    const reach = smooth(t,.46,1.28)*(1-smooth(t,7.60,8.46));
    const down = smooth(t,1.28,1.80), lift = smooth(t,2.12,2.73);
    const close = smooth(t,1.8,2.12)*(1-smooth(t,6.16,6.53));
    const shift = step.clone();
    if (trip) shift.lerp(stance,carry);
    shift.multiplyScalar(approach);
    // Step forward only once the folded forearm is above the desktop.
    shift.x *= smooth(t,.60,1.15);
    for (const {node,p,q} of pose.values()) {
      node.position.copy(p).add(shift);
      node.quaternion.copy(q);
    }
    if (trip && (bend || carry)) {
      const stride = carry < 1 ? stance.clone().sub(step) : approach < 1 ? stance : null;
      stancePose(pose, shift, bend, carry < 1 ? carry : approach, stride);
    }
    head.node.quaternion.multiply(new Q().setFromEuler(
      new THREE.Euler(0, (.36-.2*lift)*approach-.33*bend, -.27*approach, 'ZYX')));

    // Approach from above, with the elbow out to the side to clear the rear row.
    const target = home.clone().add(offset);
    // Solve the overhead pose relative to the moving shoulder. Reaching for
    // a fixed world point while still stepping would straighten the elbow
    // early and sweep the forearm across the front row.
    if (t < 1.28) target.add(shift).sub(step);
    // Curl on the way down; opening fully at desk height would sweep the
    // oversized thumb through the work surface, especially for the notebook.
    target.z += .14*(1-down) + .045*(1-close) + .245*lift;
    // Lift vertically past the tallest neighbour before pulling the object
    // towards the chest (including the notebook's protruding page marker).
    target.x -= .045*smooth(lift,.72,1);
    const anchor = shoulder.node.position;
    if (trip) {
      const above = trip.floor.clone().setZ(home.z+.245).add(offset);
      above.x -= .14;
      target.lerp(above,carry);
      if (bend) {
        const contact = trip.floor.clone().add(offset);
        contact.z += .045*(1-close);
        target.lerp(contact,bend);
        // Sweep in front of the knees rather than folding through the elbow.
        target.x += .105*Math.sin(Math.PI*bend);
      }
    }
    const direction = target.sub(anchor);
    const d = THREE.MathUtils.clamp(direction.length(), Math.abs(a-b)+.0001, a+b-.0001);
    direction.normalize();
    const pole = new V(0,-.83,1);
    pole.addScaledVector(direction, -pole.dot(direction)).normalize();
    const along = (a*a - b*b + d*d)/(2*d);
    const segment = direction.clone().multiplyScalar(along)
      .addScaledVector(pole, Math.sqrt(Math.max(0,a*a-along*along)));
    const turn = new Q().setFromUnitVectors(arm.clone().normalize(),segment.clone().normalize());
    turn.slerp(new Q(),1-reach);
    shoulder.node.quaternion.copy(turn).multiply(shoulder.q);
    upper.node.quaternion.copy(turn).multiply(upper.q);
    upper.node.position.copy(upper.p).sub(shoulder.p).applyQuaternion(turn).add(anchor);
    elbow.node.position.copy(arm).applyQuaternion(turn).add(anchor);

    // Fold the forearm before reaching over the edge instead of sweeping through it.
    const fore = direction.multiplyScalar(d).sub(segment).normalize();
    const facing = new Q().setFromUnitVectors(forearm.clone().normalize(),fore);
    const fold = new Q().setFromAxisAngle(new V(0,1,0), -.94);
    const folded = smooth(t,0,.46)*(1-smooth(t,8.46,duration));
    const outward = new Q().setFromAxisAngle(new V(0,0,1),-1.15*Math.sin(Math.PI*folded));
    elbow.node.quaternion.copy(elbow.q).slerp(fold,folded).premultiply(outward).slerp(facing,reach);
    wrist.node.position.copy(forearm).applyQuaternion(elbow.node.quaternion).add(elbow.node.position);
    wrist.node.quaternion.copy(wrist.q).slerp(fold,folded).premultiply(outward).slerp(grasp,reach);
    const curl = .7*smooth(close,0,.75) + .3*close;
    hand.setImmediate(grip.map(value => value*curl));
    if (trip && t >= 6.16) item.position.copy(trip.floor);
    else if (lift > 0) {
      item.position.copy(wrist.node.position).sub(offset);
    } else item.position.copy(home);
    if (trip) {
      const boundaries = trip.onFloor ? [1.1,2.99,4.50,6.42,7.03,7.35] : [.46,2.12,2.73,4.65,6.16,6.53];
      return boundaries.filter(end => seconds >= end).length;
    }
    if (seconds < 2.12) return '伸手拿取';
    if (seconds < 4.07) return '举起展示';
    return '放回桌面';
  }
  function restore(completed = false) {
    item.position.copy(completed && finish ? finish : original);
    hand.setImmediate([0,0,0,0,0,0]);
    for (const {node,p,q} of pose.values()) {
      node.position.copy(p);
      node.quaternion.copy(q);
    }
  }
  return {draw, restore, duration, atTarget:() => item.position.distanceTo(finish || original) < .001};
}
