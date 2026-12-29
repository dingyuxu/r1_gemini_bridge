// Node 24: PYTHON=python3 node --test checks/check_summit_contacts.mjs
// Offline: use the actual display meshes, not a mock hand or a single TCP.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {registerHooks} from 'node:module';
import test from 'node:test';

const three = new URL('../robot_view/static/vendor/three.module.js', import.meta.url);
registerHooks({resolve(name, context, next) {
  return name === 'three' ? {shortCircuit:true, url:three.href} : next(name,context);
}});
const {Vector3:V, Box3, Group, Matrix4, Triangle} = await import('three');
const {attachRevo2Hand} = await import('../robot_view/static/revo2_hand.js');
const {createTable} = await import('../robot_view/summit/static/table.js');
const {createPickup, applyReplayGrip} = await import('../robot_view/summit/static/pickup.js');

const fixture = JSON.parse(execFileSync(process.env.PYTHON || 'python3', ['-B','-c',`
import json
from robot_view.summit import tabletop, desk_game
from robot_view.summit.simulation import SummitSimulation
room = SummitSimulation()  # no thread or devices
for _ in range(300):
    room.sim.step()
model = room.r1.model
arms = []
for geom in room.scene['geoms']:
    name = room.scene['bodies'][geom['body']]['name']
    if geom['group'] != 1 or name not in ('right_elbow_link', 'right_shoulder_yaw_link'):
        continue
    mesh = geom['mesh']
    start = model.mesh_vertadr[mesh]
    arms.append([geom, model.mesh_vert[start:start+model.mesh_vertnum[mesh]].tolist()])
print(json.dumps(dict(bodies=room.scene['bodies'], pose=room.frame(), arms=arms,
    layout=desk_game.layout(tabletop.scene_layout()),
    replays={key:tabletop.build_rollout(key) for key in ('pen','eraser')})))
`], {cwd:new URL('../',import.meta.url), env:{...process.env,DEVICE:'mac'}, maxBuffer:16*1024*1024}));

const groups = fixture.bodies.map(({name}) => Object.assign(new Group(),{name}));
const wrist = groups.find(g => g.name === 'right_wrist_roll_link');
const hand = attachRevo2Hand(wrist,{initialPositions:[0,0,0,0,0,0]});
globalThis.document = {querySelector:() => ({})};
const table = createTable(new Group(),null,null,group => group.clear());
function pose({xpos,xquat}) {
  groups.forEach((g,i) => {
    g.position.fromArray(xpos,3*i);
    const j = 4*i;
    g.quaternion.set(xquat[j+1],xquat[j+2],xquat[j+3],xquat[j]);
  });
}
for (const [geom,points] of fixture.arms) {
  const mesh = new Group();
  mesh.position.fromArray(geom.pos);
  mesh.quaternion.set(...geom.quat.slice(1),geom.quat[0]);
  mesh.points = points.map(p => new V(...p));
  groups[geom.body].add(mesh);
}

// Signed distances to individual rendered parts. Test in each part's frame
// so the pen, ribbons, lid, handle and tilted leaves retain their own axes.
function separation(mesh, point) {
  const {x,y,z} = point;
  const {type,parameters:p,boundingBox:b} = mesh.geometry;
  if (type === 'SphereGeometry') return (point.length()-p.radius)*Math.min(...mesh.scale);
  if (type === 'TorusGeometry') return (Math.hypot(Math.hypot(x,y)-p.radius,z)-p.tube)*Math.min(...mesh.scale);
  if (type === 'CylinderGeometry') {
    const horizontal = mesh.parent.userData.id === 'pen';
    const along = horizontal ? x : z, radius = (p.radiusTop+p.radiusBottom)/2 + along*(p.radiusTop-p.radiusBottom)/p.height;
    return Math.max(Math.abs(along)-p.height/2,Math.hypot(y,horizontal ? z : x)-radius);
  }
  return Math.max(x-b.max.x,y-b.max.y,z-b.max.z,b.min.x-x,b.min.y-y,b.min.z-z);
}

const desk = new Box3().setFromCenterAndSize(new V(...fixture.layout.table.pos),new V(...fixture.layout.table.size));
const point = new V(), local = new V(), transform = new Matrix4();
function checkFrame(item, label, held, checkFaces = false) {
  table.group.updateMatrixWorld();
  const props = table.group.children.slice(1);
  let gap = Infinity;
  for (const prop of props) {
    prop.bounds = new Box3().setFromObject(prop);
    for (const mesh of prop.children) mesh.inverse = mesh.matrixWorld.clone().invert();
  }
  const bottom = item.position.z-item.userData.size[2]/2;
  assert.ok(bottom >= -.0001 && (!item.bounds.intersectsBox(desk) || bottom >= desk.max.z-.0001), `${label}: support`);
  for (const prop of props) if (prop !== item) {
    // The notebook's raised band does not run under either landing site.
    const onCover = prop.userData.id === 'book' && bottom >= prop.position.z+prop.userData.size[2]/2-.00005;
    assert.ok(onCover || !item.bounds.intersectsBox(prop.bounds),`${label}: overlaps ${prop.userData.id}`);
  }
  function checkMesh(mesh) {
    if (!mesh.points && !mesh.isMesh) return;
    if (!mesh.box) mesh.box = mesh.points ? new Box3().setFromPoints(mesh.points) : new Box3().setFromBufferAttribute(mesh.geometry.attributes.position);
    const box = mesh.box.clone().applyMatrix4(mesh.matrixWorld).expandByScalar(.003);
    const nearby = props.filter(p => p.bounds.intersectsBox(box));
    if (!nearby.length && !box.intersectsBox(desk) && box.min.z > 0) return;
    const verts = mesh.geometry?.attributes.position;
    for (let i=0; i<(mesh.points?.length ?? verts.count); i++) {
      if (mesh.points) point.copy(mesh.points[i]); else point.fromBufferAttribute(verts,i);
      point.applyMatrix4(mesh.matrixWorld);
      assert.ok(point.z >= 0 && !desk.containsPoint(point), `${label}: desk or floor`);
    }
    for (const prop of nearby) for (const part of prop.children) {
      if (!box.intersectsBox(new Box3().setFromObject(part))) continue;
      transform.multiplyMatrices(part.inverse,mesh.matrixWorld);
      // A narrow seam can intersect the middle of a finger without crossing
      // any of its eight vertices. Check faces at the fixed grasp, too.
      if (checkFaces && prop === item && mesh.geometry?.type === 'BoxGeometry') {
        const inverse = transform.clone().invert(), triangle = new Triangle();
        const {index, attributes:{position}} = part.geometry;
        for (let j=0; j<(index?.count ?? position.count); j+=3) {
          triangle.a.fromBufferAttribute(position,index ? index.getX(j) : j).applyMatrix4(inverse);
          triangle.b.fromBufferAttribute(position,index ? index.getX(j+1) : j+1).applyMatrix4(inverse);
          triangle.c.fromBufferAttribute(position,index ? index.getX(j+2) : j+2).applyMatrix4(inverse);
          if (mesh.box.intersectsTriangle(triangle)) assert.fail(`${label}: finger intersects ${part.geometry.type}`);
        }
      }
      for (let i=0; i<(mesh.points?.length ?? verts.count); i++) {
        if (mesh.points) local.copy(mesh.points[i]); else local.fromBufferAttribute(verts,i);
        const d = separation(part,local.applyMatrix4(transform));
        if (d < -.00005) assert.fail(`${label}: ${mesh.parent.name} penetrates ${prop.userData.id} by ${-d*1000} mm`);
        if (prop === item && mesh.isMesh) gap = Math.min(gap,d);
      }
    }
  }
  for (const g of groups) if (g.children.length) {
    g.updateMatrixWorld();
    g.traverseVisible(checkMesh);
  }
  if (held) assert.ok(gap < .0025,`${label}: no pad contact (${gap*1000} mm)`);
}

test('all eight targets: approach, show, carry, floor release and return', () => {
  pose(fixture.pose);
  table.load(fixture.layout);
  assert.equal(fixture.layout.objects.length,8);
  for (const action of ['show','floor','table']) for (const {id} of fixture.layout.objects) {
    const trip = table.transfer(id,action), {item} = trip;
    const clip = createPickup(groups,hand,item,action === 'show' ? null : trip);
    const prev = item.position.clone(), phases = new Set();
    for (let i=0; i<=Math.round(60*clip.duration); i++) {
      const seconds = i/60;
      phases.add(clip.draw(seconds));
      const t = action === 'show' ? Math.min(seconds,clip.duration-seconds) : trip.onFloor ? clip.duration-seconds : seconds;
      checkFrame(item,`${id}/${action} ${seconds.toFixed(3)}`,t >= 2.12 && t <= 6.16, i === 150 && action === 'show');
      assert.ok(item.position.distanceTo(prev) < .035,`${id}/${action}: discontinuous motion`);
      prev.copy(item.position);
    }
    assert.equal(phases.size,action === 'show' ? 3 : 7);
    assert.ok(clip.atTarget());
    clip.restore(true);
    trip.commit();
  }
});

for (const [id, replay] of Object.entries(fixture.replays)) test(`calibrated ${id} replay`, () => {
  table.load(replay);
  const item = table.replayItem(id);
  for (const frame of replay.frames) {
    pose(frame);
    table.update(frame.objects);
    applyReplayGrip(hand,frame.grip,item);
    checkFrame(item,`${id} ${frame.t}`,frame.grip === 1,frame.grip > 0);
  }
});
