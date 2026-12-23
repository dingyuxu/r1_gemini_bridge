// 桌面坐标、几何尺寸和抓放帧来自本机 MuJoCo；页边、笔夹、桌腿等只作视觉细节。
import * as THREE from 'three';

const V = THREE.Vector3;
const colors = {pen:0x185fea, book:0xffcf40, eraser:0xff7776, cup:0x55cfc4, bottle:0x69a8f2, ball:0xff913c, box:0xaa98ee};
const labels = {pen:'蓝色笔', book:'黄色笔记本', eraser:'粉色橡皮'};

function mesh(group, geometry, color, offset = [0,0,0], metalness = .04) {
  const obj = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({color, roughness:.48, metalness}));
  obj.position.fromArray(offset);
  obj.castShadow = obj.receiveShadow = true;
  group.add(obj);
  return obj;
}
function box(group, size, color, offset, radius = 0) {
  const [x,y,z] = size;
  if (!radius) return mesh(group, new THREE.BoxGeometry(x,y,z), color, offset);
  const a=x/2, b=y/2, r=Math.min(a,b,radius);
  const shape = new THREE.Shape();
  shape.moveTo(-a+r,-b);
  shape.lineTo(a-r,-b); shape.quadraticCurveTo(a,-b,a,-b+r);
  shape.lineTo(a,b-r); shape.quadraticCurveTo(a,b,a-r,b);
  shape.lineTo(-a+r,b); shape.quadraticCurveTo(-a,b,-a,b-r);
  shape.lineTo(-a,-b+r); shape.quadraticCurveTo(-a,-b,-a+r,-b);
  const g = new THREE.ExtrudeGeometry(shape,{depth:z, bevelEnabled:false, curveSegments:6});
  g.translate(0,0,-z/2);
  return mesh(group,g,color,offset);
}
function cylinder(group, top, bottom, height, color, offset, horizontal = false) {
  const g = new THREE.CylinderGeometry(top,bottom,height,32);
  if (horizontal) g.rotateZ(-Math.PI/2); else g.rotateX(Math.PI/2);
  return mesh(group,g,color,offset,color===0xc1cfdf ? .65 : .05);
}

function tableMesh(table) {
  const root = new THREE.Group();
  const [x,y,z] = table.pos, [a,b,c] = table.size;
  const h = z - c/2;
  box(root, [a,b,c-.005], 0xcca780,[x,y,z-.0025],.026);
  box(root, [a,b,.005], 0xfff5de,[x,y,z+c/2-.0025],.026);
  for (const i of [-1,1]) {
    const py = y+i*(b/2-.052);
    box(root,[a-.05,.039,.045],0x2e425f,[x,py,h-.022]);
    for (const j of [-1,1]) {
      const px = x+j*(a/2-.055);
      box(root,[.033,.034,h-.014],0x425573,[px,py,(h+.014)/2],.005);
      box(root,[.035,.036,.014],0x172944,[px,py,.007],.006);
    }
    box(root,[a-.11,.031,.028],0x425573,[x,py,.055]);
  }
  return root;
}

function prop({id, kind = id, size, color}) {
  const group = new THREE.Group(), [a,b,c] = size;
  const tint = color || colors[kind];
  if (kind === 'book') {
    box(group,[a-.004,b-.004,c-.004],0xfffbed,[0,0,0],.009);
    for (const z of [-1,1]) box(group,[a,b,.0025],tint,[0,0,z*(c/2-.00125)],.01);
    box(group,[a,.005,c],tint,[0,b/2-.0025,0],.002);
    box(group,[a,.006,c+.001],0xbf851b,[0,-b*.365,0],.002);
    box(group,[.023,.009,.001],0x2468e4,[-a*.52, .02, 0]);
  } else if (kind === 'pen') {
    const r = c/2;
    cylinder(group,r,r,.8*a,tint,[0,0,0],true);
    cylinder(group,r*.95,.0007,.1*a,0xc1cfdf,[-a*.45,0,0],true);
    cylinder(group,r*.68,r*.68,.1*a,0xc1cfdf,[a*.45,0,0],true);
    for (const x of [-.16,.32]) cylinder(group,r*1.02,r*1.02,.003,0xc1cfdf,[a*x,0,0],true);
    box(group,[a*.24,.003,.002],0xc1cfdf,[a*.235,0,r+.0006]);
  } else if (kind === 'cup' || kind === 'bottle') {
    const r = a/2;
    if (kind === 'cup') {
      cylinder(group,r,r*.85,c,tint);
      cylinder(group,r*.86,r*.86,.001,0x563e31,[0,0,c/2]);
      const handle = mesh(group,new THREE.TorusGeometry(r*.57,.005,12,32),tint,[r,0,.002]);
      handle.rotation.x = Math.PI/2;
    } else {
      cylinder(group,r,r,.74*c,tint,[0,0,-.13*c]);
      cylinder(group,r*.4,r,.15*c,tint,[0,0,.315*c]);
      cylinder(group,r*.42,r*.42,.11*c,0x274065,[0,0,.445*c]);
    }
  } else if (kind === 'ball') mesh(group,new THREE.SphereGeometry(a/2,32,20),tint);
  else box(group,size,tint,[0,0,0],.006);
  return group;
}

export function createTable(scene, camera, element, clear) {
  const group = new THREE.Group(), items = new Map();
  scene.add(group);
  const tag = document.querySelector('#targetTag');
  const radius = .043;
  const ring = new THREE.Mesh(new THREE.RingGeometry(radius-.004,radius,64),
    new THREE.MeshBasicMaterial({color:0x1865ff, side:THREE.DoubleSide, transparent:true, opacity:.85}));
  scene.add(ring);
  let selected = null, layout;
  function update(poses) {
    for (const [id, data] of Object.entries(poses)) {
      const obj = items.get(id);
      if (!obj) continue;
      obj.position.fromArray(data);
      obj.quaternion.set(data[4], data[5], data[6], data[3]);
    }
  }
  function load(data) {
    clear(group); items.clear(); selected = null;
    layout = data;
    group.add(tableMesh(data.table));
    for (const item of data.objects) {
      const node = prop(item);
      node.userData = item;
      items.set(item.id,node);
      group.add(node);
    }
    update(data.poses);
  }
  function highlight(id) {
    selected = items.get(id);
    if (selected) tag.textContent = selected.userData.label || labels[id];
  }
  function draw() {
    const show = selected && group.visible;
    tag.hidden = !show;
    ring.visible = !!show;
    if (!show) return;
    ring.position.copy(selected.position);
    ring.position.z = layout.table.pos[2] + layout.table.size[2]/2 + .002;
    const r = Math.min(.16, Math.max(.047, selected.userData.size[0]*.68));
    ring.scale.setScalar(r/radius);
    const pos = new V().copy(selected.position);
    pos.z += selected.userData.size[2]/2 + .008;
    pos.project(camera);
    tag.hidden = pos.z > 1 || pos.z < -1 || Math.abs(pos.x) > .94 || Math.abs(pos.y) > .93;
    tag.style.left = `${(1+pos.x) * element.clientWidth/2}px`;
    tag.style.top = `${(1-pos.y) * element.clientHeight/2}px`;
  }
  return {group, load, update, highlight, draw};
}
