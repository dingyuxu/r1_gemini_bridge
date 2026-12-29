// 桌面坐标、几何尺寸和抓放帧来自本机 MuJoCo；页边、笔夹、桌腿等只作视觉细节。
import * as THREE from 'three';

const V = THREE.Vector3;
const colors = {pen:0x185fea, book:0xffcf40, eraser:0xff7776, cup:0x55cfc4, bottle:0x69a8f2, ball:0xff913c, box:0xaa98ee};
const labels = {pen:'蓝色笔', book:'黄色笔记本', eraser:'粉色橡皮'};

// A lighter or darker version of an item's own colour, for canvases and materials alike.
function shade(color, lightness) {
  return new THREE.Color(color).offsetHSL(0,0,lightness).getStyle();
}
// Glaze, lacquer and satin get a clear coat. Paper, rubber and soil stay matt, and so does
// every level face: a glossy one mirrors the rim light into the desk view and turns white.
function finish(color, roughness = .48, coat = 0, more) {
  const options = {color, roughness, metalness:.04, ...more};
  return coat ? new THREE.MeshPhysicalMaterial({...options, clearcoat:coat, clearcoatRoughness:.3})
    : new THREE.MeshStandardMaterial(options);
}
const metal = () => finish(0xc1cfdf,.3,0,{metalness:.65});
// A printed part: the drawing carries the colour. Without one, keep the plain colour.
function printed(color, map, roughness, coat, more) {
  return finish(map ? 0xffffff : color,roughness,coat,{map, ...more});
}

function mesh(group, geometry, look, offset = [0,0,0]) {
  const obj = new THREE.Mesh(geometry, look.isMaterial ? look : finish(look));
  obj.position.fromArray(offset);
  obj.castShadow = obj.receiveShadow = true;
  group.add(obj);
  return obj;
}
// A rounded slab. A bevel also softens the top and bottom edges without changing the size.
function box(group, size, look, offset, radius = 0, bevel = 0) {
  const [x,y,z] = size;
  if (!radius) return mesh(group, new THREE.BoxGeometry(x,y,z), look, offset);
  const a=x/2-bevel, b=y/2-bevel, r=Math.max(.0005,Math.min(a,b,radius-bevel));
  const shape = new THREE.Shape();
  shape.moveTo(-a+r,-b);
  shape.lineTo(a-r,-b); shape.quadraticCurveTo(a,-b,a,-b+r);
  shape.lineTo(a,b-r); shape.quadraticCurveTo(a,b,a-r,b);
  shape.lineTo(-a+r,b); shape.quadraticCurveTo(-a,b,-a,b-r);
  shape.lineTo(-a,-b+r); shape.quadraticCurveTo(-a,-b,-a+r,-b);
  const g = new THREE.ExtrudeGeometry(shape,{depth:z-2*bevel, bevelEnabled:bevel > 0, bevelThickness:bevel,
    bevelSize:bevel, bevelSegments:3, curveSegments:6});
  g.translate(0,0,bevel-z/2);
  return mesh(group,g,look,offset);
}
function cylinder(group, top, bottom, height, look, offset, horizontal = false, open = false) {
  const g = new THREE.CylinderGeometry(top,bottom,height,48,1,open);
  if (horizontal) g.rotateZ(-Math.PI/2); else g.rotateX(Math.PI/2);
  return mesh(group,g,look,offset);
}
// Extruded parts carry uvs in metres. Spread one drawing over the whole part instead.
function wrap(part, uv) {
  const {position, uv:target} = part.geometry.attributes, point = new V();
  for (let i=0; i<position.count; i++) target.setXY(i,...uv(point.fromBufferAttribute(position,i)));
}

// Drawn once per colour and shared between layouts. Where there is no 2D canvas (the
// offline checks) this returns null and the parts keep their plain colours. Photo desks
// bring new colours all day, so only the most recently used drawings are kept: far more
// than one desk needs, so a drawing that is dropped is no longer on any item.
const drawings = new Map();
function drawing(key, width, height, draw, {data = false, repeat = [1,1], turn = 0} = {}) {
  let map = drawings.get(key);
  if (map === undefined) {
    const canvas = globalThis.document?.createElement?.('canvas'), ctx = canvas?.getContext?.('2d');
    map = null;
    if (ctx) {
      canvas.width = width; canvas.height = height;
      draw(ctx,width,height);
      map = new THREE.CanvasTexture(canvas);
      if (!data) map.colorSpace = THREE.SRGBColorSpace;
      map.wrapS = map.wrapT = THREE.RepeatWrapping;
      map.repeat.set(...repeat);
      map.offset.x = turn;
      map.anisotropy = 4;
    }
  }
  drawings.delete(key);
  drawings.set(key,map);
  if (drawings.size > 64) {
    const [oldest, unused] = drawings.entries().next().value;
    drawings.delete(oldest);
    unused?.dispose();
  }
  return map;
}
const noise = i => { const s = Math.sin(i*12.9898+78.233)*43758.5453; return s-Math.floor(s); };
// A four-pointed sparkle. Squeeze it sideways where the drawing is wrapped around a cylinder.
function sparkle(ctx, x, y, size, squeeze = 1) {
  ctx.beginPath();
  for (let i=0; i<8; i++) {
    const radius = i%2 ? .24*size : size;
    ctx.lineTo(x+squeeze*radius*Math.sin(i*Math.PI/4), y-radius*Math.cos(i*Math.PI/4));
  }
  ctx.fill();
}
// Height maps: fine grain for leather and rubber, parallel ribs for a cap or a grip.
const grain = () => drawing('grain',128,128,(ctx,w,h) => {
  const image = ctx.createImageData(w,h);
  for (let i=0; i<w*h; i++) image.data.fill(150+105*noise(i),4*i,4*i+3).fill(255,4*i+3,4*i+4);
  ctx.putImageData(image,0,0);
},{data:true, repeat:[6,6]});
const ribs = (around, count) => drawing(`ribs ${around} ${count}`,8,8,ctx => {
  ctx.fillStyle = '#fff'; ctx.fillRect(0,0,8,8);
  ctx.fillStyle = '#444'; ctx.fillRect(0,0,around ? 3 : 8,around ? 8 : 3);
},{data:true, repeat:around ? [count,1] : [1,count]});

// The mug's own colour with a pale band near the foot and a sparkle facing the room.
const mug = tint => drawing(`mug ${tint}`,512,256,(ctx,w,h) => {
  ctx.fillStyle = shade(tint,0); ctx.fillRect(0,0,w,h);
  ctx.fillStyle = shade(tint,.16); ctx.fillRect(0,.79*h,w,.04*h); ctx.fillRect(0,.86*h,w,.014*h);
  ctx.fillStyle = '#fffdf4'; sparkle(ctx,w/2,.42*h,.17*h,.71);
},{turn:.56});
// Coffee from above: dark brew, crema along the wall and a glint that is painted on, not reflected.
const coffee = () => drawing('coffee',256,256,(ctx,w,h) => {
  const brew = ctx.createRadialGradient(w/2,h/2,0,w/2,h/2,w/2);
  for (const [stop,tone] of [[0,'#5a3725'],[.68,'#472b1d'],[.85,'#6f4a31'],[.96,'#a67c55'],[1,'#8a6242']]) brew.addColorStop(stop,tone);
  ctx.fillStyle = brew; ctx.fillRect(0,0,w,h);
  ctx.strokeStyle = '#fff3dc80'; ctx.lineWidth = .035*w; ctx.lineCap = 'round';
  ctx.beginPath(); ctx.arc(w/2,h/2,.28*w,1.1*Math.PI,1.4*Math.PI); ctx.stroke();
});
// A paper label: two waves in the bottle's colour, a droplet and a few lines of small print.
const wrapper = tint => drawing(`wrapper ${tint}`,512,192,(ctx,w,h) => {
  ctx.fillStyle = '#fbfdff'; ctx.fillRect(0,0,w,h);
  for (const [level,swell,phase,tone] of [[.70,.07,0,.02],[.84,.05,1.3,.2]]) {
    ctx.fillStyle = shade(tint,tone);
    ctx.beginPath(); ctx.moveTo(0,h);
    for (let x=0; x<=w; x+=8) ctx.lineTo(x,h*(level+swell*Math.sin(8*Math.PI*x/w+phase)));
    ctx.lineTo(w,h); ctx.fill();
  }
  const s = .2*h;
  ctx.save(); ctx.translate(w/2,.36*h); ctx.scale(.6,1);
  ctx.fillStyle = shade(tint,-.04);
  ctx.beginPath(); ctx.moveTo(0,-s);
  ctx.bezierCurveTo(.95*s,.1*s,.6*s,s,0,s); ctx.bezierCurveTo(-.6*s,s,-.95*s,.1*s,0,-s); ctx.fill();
  ctx.restore();
  ctx.fillStyle = '#9aa9c0';
  for (const [i,length] of [.2,.14,.17].entries()) ctx.fillRect(.63*w,h*(.2+.1*i),length*w,.035*h);
},{turn:.32});
// Notebook cover: stitched border, a title plate and a small sparkle. The edges stay plain.
const jacket = tint => drawing(`jacket ${tint}`,512,384,(ctx,w,h) => {
  ctx.fillStyle = shade(tint,0); ctx.fillRect(0,0,w,h);
  ctx.strokeStyle = shade(tint,-.09); ctx.lineWidth = 3;
  ctx.beginPath(); ctx.roundRect(16,16,w-32,h-32,22); ctx.stroke();
  ctx.fillStyle = '#fff8e6'; ctx.beginPath(); ctx.roundRect(.56*w,.16*h,.32*w,.26*h,10); ctx.fill();
  ctx.fillStyle = '#b7a989'; ctx.fillRect(.6*w,.235*h,.24*w,5); ctx.fillRect(.6*w,.305*h,.16*w,5);
  ctx.fillStyle = shade(tint,-.16); sparkle(ctx,.14*w,.6*h,.05*h);
});
const sheets = () => drawing('sheets',8,64,(ctx,w,h) => {
  ctx.fillStyle = '#fffbed'; ctx.fillRect(0,0,w,h);
  ctx.fillStyle = '#d9cfb6';
  for (let y=3; y<h; y+=4) ctx.fillRect(0,y,w,1);
});
// Eraser sleeve: white paper between a navy edge and an edge in the eraser's colour.
const sleeve = tint => drawing(`sleeve ${tint}`,256,128,(ctx,w,h) => {
  ctx.fillStyle = '#fffaf4'; ctx.fillRect(0,0,w,h);
  ctx.fillStyle = '#2b3f7c'; ctx.fillRect(0,0,w,.2*h);
  ctx.fillStyle = shade(tint,-.04); ctx.fillRect(0,.8*h,w,.2*h); sparkle(ctx,.26*w,.5*h,.16*h);
  ctx.fillStyle = '#8f98ad'; ctx.fillRect(.44*w,.4*h,.4*w,.07*h); ctx.fillRect(.44*w,.56*h,.26*w,.07*h);
});
// Wrapping paper, one tile per 33 mm: extruded parts already have uvs in metres.
const dots = tone => drawing(`dots ${tone}`,128,128,(ctx,w,h) => {
  ctx.fillStyle = shade(tone,0); ctx.fillRect(0,0,w,h);
  ctx.fillStyle = shade(tone,.1);
  for (const [x,y] of [[.5,.5],[0,0],[1,0],[0,1],[1,1]]) { ctx.beginPath(); ctx.arc(x*w,y*h,.13*w,0,2*Math.PI); ctx.fill(); }
},{repeat:[30,30]});
const card = () => drawing('card',96,64,(ctx,w,h) => {
  ctx.fillStyle = '#fff3d4'; ctx.fillRect(0,0,w,h);
  ctx.strokeStyle = '#d9b877'; ctx.lineWidth = 3; ctx.strokeRect(4,4,w-8,h-8);
  ctx.fillStyle = '#9757e9'; sparkle(ctx,.6*w,.5*h,.26*h);
  ctx.fillStyle = '#b79a63'; ctx.beginPath(); ctx.arc(.16*w,.5*h,5,0,2*Math.PI); ctx.fill();
});
const soil = () => drawing('soil',128,128,(ctx,w,h) => {
  ctx.fillStyle = '#4a2f20'; ctx.fillRect(0,0,w,h);
  for (let i=0; i<420; i++) {
    ctx.fillStyle = ['#6b4a34','#34201a','#7d5c44','#2a1913'][i%4];
    ctx.beginPath(); ctx.arc(noise(i)*w,noise(i+999)*h,1+2.2*noise(i+77),0,2*Math.PI); ctx.fill();
  }
});
// Basketball leather. The seams are two great circles and two side loops; they are
// painted and embossed rather than raised, so the ball stays an exact sphere.
const basketball = (tint, relief = false) => drawing(`ball ${tint} ${relief}`,relief ? 512 : 1024,relief ? 256 : 512,(ctx,w,h) => {
  const image = ctx.createImageData(w,h), {data} = image, seam = [.14,.08,.05];
  const leather = new THREE.Color(tint).getRGB({},THREE.SRGBColorSpace), rgb = [leather.r,leather.g,leather.b];
  for (let j=0; j<h; j++) {
    const polar = Math.PI*(j+.5)/h, y = Math.cos(polar);
    for (let i=0; i<w; i++) {
      const z = Math.sin(2*Math.PI*(i+.5)/w)*Math.sin(polar);
      const loop = Math.abs(Math.abs(z)-.4-.55*y*y)/Math.hypot(1,1.1*y);
      const open = THREE.MathUtils.smoothstep(Math.min(Math.abs(z),Math.abs(y),loop),.014,.03);
      const at = 4*(i+j*w), speck = noise(i+j*w);
      if (relief) data.fill(255*open*(.7+.3*speck),at,at+3);
      else for (let k=0; k<3; k++) data[at+k] = 255*(seam[k]*(1-open)+rgb[k]*open)*(.94+.06*speck);
      data[at+3] = 255;
    }
  }
  ctx.putImageData(image,0,0);
},{data:relief});
// One succulent leaf, darker at the base and paler towards the tip and along the rim.
function foliage(color) {
  const g = new THREE.SphereGeometry(1,20,14), {position} = g.attributes;
  const base = new THREE.Color(color).offsetHSL(0,.04,-.1), tip = new THREE.Color(color).offsetHSL(.02,0,.13);
  const tones = new Float32Array(3*position.count), tone = new THREE.Color();
  for (let i=0; i<position.count; i++) {
    const along = .5+.5*position.getZ(i), rim = Math.abs(position.getX(i));
    tone.copy(base).lerp(tip,Math.min(1,along**1.5+.35*rim**3)).toArray(tones,3*i);
  }
  g.setAttribute('color',new THREE.BufferAttribute(tones,3));
  return g;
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

// Every part the hand closes on (rim cone, cap, barrel, cover, leaves, lid, bow) keeps the
// shape and size the grasps were fitted to. Added detail is painted on, or lies inside
// those shapes, or sits where the hand does not reach.
function prop({id, kind = id, size, color}) {
  const group = new THREE.Group(), [a,b,c] = size;
  const tint = color || colors[kind];
  if (kind === 'book') {
    // Sheets visible along the edges, a printed front cover, cloth spine, elastic band, ribbon.
    wrap(box(group,[a-.004,b-.004,c-.004],printed(0xfffbed,sheets(),.9),[0,0,0],.009), p => [0,p.z/(c-.004)+.5]);
    box(group,[a,b,.0025],finish(tint,.62),[0,0,.00125-c/2],.01);
    wrap(box(group,[a,b,.0025],printed(tint,jacket(tint),.62,0,{bumpMap:grain(), bumpScale:.4}),[0,0,c/2-.00125],.01),
      p => [p.x/a+.5,p.y/b+.5]);
    box(group,[a,.005,c],shade(tint,-.12),[0,b/2-.0025,0],.002);
    box(group,[a,.006,c+.0005],0x8a5a12,[0,-b*.365,.00025],.002);
    box(group,[.023,.009,.001],0xe2483d,[-a*.52, .02, 0]);
  } else if (kind === 'pen') {
    // Lacquered barrel, ribbed rubber grip, two-stage metal tip, clip and push button.
    const r = c/2, lacquer = () => finish(tint,.3,.7);
    cylinder(group,r,r,.56*a,lacquer(),[.12*a,0,0],true);
    cylinder(group,r,r,.24*a,finish(shade(tint,-.2),.9,0,{bumpMap:ribs(false,12), bumpScale:1.5}),[-.28*a,0,0],true);
    cylinder(group,r*.95,r*.34,.065*a,metal(),[-.4325*a,0,0],true);
    cylinder(group,r*.26,r*.06,.035*a,finish(0x7d8796,.35,0,{metalness:.7}),[-.4825*a,0,0],true);
    cylinder(group,r*.68,r*.68,.04*a,metal(),[.42*a,0,0],true);
    cylinder(group,r*.5,r*.5,.06*a,lacquer(),[.47*a,0,0],true);
    for (const x of [-.16,.32]) cylinder(group,r*1.02,r*1.02,.003,metal(),[a*x,0,.02*r],true);
    box(group,[a*.24,.003,.002],metal(),[a*.235,0,r+.0006]);
  } else if (kind === 'cup' || kind === 'bottle') {
    const r = a/2;
    if (kind === 'cup') {
      // A hollow glazed mug. The outer wall is the cone the fingers hold; the lip, the
      // pale inside and the coffee all lie within it.
      const foot = .85*r, wall = Math.min(.0038,.09*r), base = .07*c, level = .37*c;
      const outer = z => foot+(r-foot)*(z/c+.5), glaze = () => finish(tint,.26,.8);
      cylinder(group,r,foot,c,printed(tint,mug(tint),.26,.8),[0,0,0],false,true);
      cylinder(group,outer(c/2-wall/2)-wall,outer(base-c/2)-wall,c-base-wall/2,
        finish(0xf6f1e6,.3,.6,{side:THREE.BackSide}),[0,0,(base-wall/2)/2],false,true);
      mesh(group,new THREE.TorusGeometry(outer(c/2-wall/2)-wall/2-.0002,wall/2,10,64),glaze(),[0,0,c/2-wall/2]);
      mesh(group,new THREE.CircleGeometry(outer(level)-wall,48),printed(0x4b2f21,coffee(),.95),[0,0,level]);
      mesh(group,new THREE.CircleGeometry(foot,48),finish(shade(tint,-.08),.5),[0,0,-c/2]).rotation.x = Math.PI;
      // An ear-shaped handle whose two ends meet the wall, inside the old ring's outline.
      const ear = new THREE.TorusGeometry(.5*r,.0048,14,40,1.16*Math.PI).rotateZ(-.58*Math.PI);
      const handle = mesh(group,ear,glaze(),[outer(.01*c)+.09*r,0,.01*c]);
      handle.rotation.x = Math.PI/2;
      handle.scale.set(.86,1.18,1);
    } else {
      // The shoulder cone and the cap are the gripped parts. Added: a rounded foot, fine
      // ribs in the plastic, a wrap-around label and a cap with a knurled side and a smooth top.
      const plastic = ribbed => finish(tint,.2,.7,ribbed && {bumpMap:ribs(false,24), bumpScale:.6});
      cylinder(group,r,r,.71*c,plastic(true),[0,0,-.115*c]);
      cylinder(group,r,.86*r,.03*c,plastic(),[0,0,-.485*c]);
      cylinder(group,r*.4,r,.15*c,plastic(),[0,0,.315*c]);
      cylinder(group,r*.42,r*.42,.11*c,finish(0x1f3558,.7,0,{bumpMap:ribs(true,30), bumpScale:2}),[0,0,.445*c],false,true);
      mesh(group,new THREE.CircleGeometry(r*.42,48),finish(0x1f3558,.7),[0,0,.5*c]);
      cylinder(group,r*1.01,r*1.01,.3*c,printed(0xc8edff,wrapper(tint),.5,.2),[0,0,-.1*c],false,true);
    }
  } else if (kind === 'plant') {
    // A glazed pot with a rounded lip, on a saucer. The leaves keep their size and pose; only
    // their shading changes.
    const glaze = tone => finish(tone,.35,.6);
    cylinder(group,.036,.033,.005,finish(shade(tint,-.08),.7),[0,0,.0025-c/2]);
    cylinder(group,.039,.029,.063,glaze(tint),[0,0,.0315-c/2]);
    cylinder(group,.042,.042,.0095,glaze(0x167141),[0,0,.05575-c/2]);
    mesh(group,new THREE.TorusGeometry(.0395,.0025,10,48),glaze(0x167141),[0,0,.0605-c/2]);
    cylinder(group,.037,.037,.003,printed(0x543625,soil(),.95),[0,0,.063-c/2]);
    for (let i=0; i<10; i++) {
      const angle = i * 2.4, tilt = .22 + i*.095;
      const direction = new V(Math.cos(angle)*Math.sin(tilt),Math.sin(angle)*Math.sin(tilt),Math.cos(tilt));
      const leaf = mesh(group,foliage([0x65bf43,0x299b4f,0x168945][i%3]),finish(0xffffff,.5,.25,{vertexColors:true}));
      leaf.scale.set(.013,.019,.044);
      leaf.quaternion.setFromUnitVectors(new V(0,0,1),direction);
      leaf.position.copy(direction).multiplyScalar(.039);
      leaf.position.z += .066-c/2;
    }
  } else if (kind === 'gift') {
    // Dotted wrapping paper, a ribbon with a satin bow and knot, and a gift tag on the side
    // facing the room.
    const satin = flat => flat ? finish(0xffecac,.65) : finish(0xffecac,.32,.5);
    const paper = tone => printed(tone,dots(tone),.62);
    box(group,[a*.96,b*.96,.61*c],paper(tint),[0,0,-.195*c],.006);
    box(group,[a,b,.19*c],paper(0xb482fb),[0,0,.205*c],.006);
    for (const sign of [-1,1]) {
      box(group,[.017,b+.001,.801*c],satin(true),[0,0,-.0995*c]).rotation.z = sign === 1 ? 0 : Math.PI/2;
      const bow = mesh(group,new THREE.TorusGeometry(.013,.0035,10,28),satin(),[0,sign*.015,.389*c]);
      bow.scale.set(.50,1.15,.66);
      bow.rotation.y = Math.PI/2;
      bow.rotation.x = sign*.35;
    }
    mesh(group,new THREE.SphereGeometry(.0052,16,12),satin(),[0,0,.389*c]);
    const tag = mesh(group,new THREE.PlaneGeometry(.026,.018),printed(0xfff3d4,card(),.8),[.48*a+.0004,-.2*b,-.06*c]);
    tag.rotation.set(Math.PI/2,0,Math.PI/2,'ZYX');
    tag.castShadow = false;
  } else if (kind === 'ball') {
    const r = a/2;
    if (id === 'ball') {
      const leather = basketball(tint);
      mesh(group,new THREE.SphereGeometry(r,48,32),printed(tint,leather,.66,0,
        {bumpMap:leather && basketball(tint,true), bumpScale:1.2})).rotation.set(.5,.25,.35);
    } else mesh(group,new THREE.SphereGeometry(r,40,24),finish(tint,.4,.4));
  } else if (kind === 'eraser') {
    // Soft-edged rubber in a printed paper sleeve.
    box(group,size,finish(tint,.92),[0,0,0],.006,Math.min(.0028,.2*c));
    wrap(box(group,[a*.36,b+.001,c+.0005],printed(0xffb0c7,sleeve(tint),.8),[.12*a,0,.00025],.002),
      p => [p.x/(a*.36)+.5,p.y/(b+.001)+.5]);
  } else {
    box(group,size,finish(tint,.7),[0,0,0],.006,Math.min(.003,.15*c));
  }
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
  // Per-viewer placements survive switching to the separate photo/replay table.
  const ground = new Map();
  function update(poses) {
    for (const [id, data] of Object.entries(poses)) {
      const obj = items.get(id);
      if (!obj) continue;
      obj.position.fromArray(data);
      obj.quaternion.set(data[4], data[5], data[6], data[3]);
    }
    // Soft contacts in the recorded simulation compress by up to 1 mm on
    // impact. Correct only that visual inset, never the recorded poses.
    const book = items.get('book');
    if (!layout.sample && book && items.has('pen') && items.has('eraser')) {
      const top = layout.table.pos[2] + layout.table.size[2]/2;
      for (const obj of [book,items.get('pen'),items.get('eraser')]) {
        const overBook = obj !== book && ['x','y'].every((axis,i) =>
          Math.abs(obj.position[axis]-book.position[axis]) < book.userData.size[i]/2);
        const surface = overBook ? book.position.z + book.userData.size[2]/2 : top;
        const inset = surface + obj.userData.size[2]/2 - obj.position.z;
        if (inset > 0 && inset < .0011) obj.position.z += inset;
      }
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
    if (layout.sample) for (const [id,pos] of ground) items.get(id)?.position.copy(pos);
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
    ring.position.z = selected.position.z - selected.userData.size[2]/2 + .002;
    const r = Math.min(.16, Math.max(.047, selected.userData.size[0]*.68));
    ring.scale.setScalar(r/radius);
    const pos = new V().copy(selected.position);
    pos.z += selected.userData.size[2]/2 + .008;
    pos.project(camera);
    tag.hidden = pos.z > 1 || pos.z < -1 || Math.abs(pos.x) > .94 || Math.abs(pos.y) > .93;
    tag.style.left = `${(1+pos.x) * element.clientWidth/2}px`;
    tag.style.top = `${(1-pos.y) * element.clientHeight/2}px`;
  }
  // Never lift from a replay, uploaded photo, or camera-generated table.
  function revealed(id) {
    return layout?.sample && selected?.userData.id === id ? selected : null;
  }
  function transfer(id, destination) {
    const item = layout?.sample && items.get(id);
    if (!item) throw new Error('只能操作当前虚拟桌上的物品');
    const onFloor = ground.has(id);
    if (destination === 'show' && onFloor) throw new Error('物品在地上，请先把它放回桌上');
    const desk = new V().fromArray(layout.poses[id]);
    // Keep the landing spots outside the table and distinct for successive tasks.
    let floor = ground.get(id);
    if (!floor) {
      for (let i=0; i<8; i++) {
        const pos = new V(i%2 ? .61 : .36, -.87-.25*Math.floor(i/2), item.userData.size[2]/2);
        if ([...ground.values()].every(p => Math.hypot(p.x-pos.x,p.y-pos.y) > .22)) { floor = pos; break; }
      }
    }
    return {item, desk, floor, onFloor, commit() {
      if (destination === 'floor') ground.set(id, floor);
      if (destination === 'table') ground.delete(id);
    }};
  }
  function replayItem(id) {
    return !layout?.sample && items.get(id);
  }
  function resetDesk() {
    ground.clear();
    if (layout?.sample) update(layout.poses);
    highlight(null);
  }
  return {group, load, update, highlight, draw, revealed, transfer, replayItem, resetDesk};
}
