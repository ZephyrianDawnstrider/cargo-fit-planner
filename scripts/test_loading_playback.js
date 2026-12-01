/* Exercise the shipped playback without a browser package or timing sleeps. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../optimization/templates/optimization/loading_playback.js'), 'utf8');

class Element {
  constructor() { this.attrs = {}; this.children = []; this.events = {}; this.hidden = true; }
  getAttribute(key) { return this.attrs[key]; }
  setAttribute(key, value) { this.attrs[key] = value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  addEventListener(name, cb) { this.events[name] = cb; }
  click() { assert(!this.disabled); this.events.click(); }
}

function setup(reduced) {
  const elements = new Map();
  for (const sel of ['svg','[data-progress]','[data-play]','[data-pause]','[data-next]','[data-reset]',
                     '[data-controls]','script[type="application/json"]']) elements.set(sel, new Element());
  elements.get('script[type="application/json"]').textContent = JSON.stringify({
    length: 200, width: 100, door_lo: 25, door_hi: 75, steps: [
      {item_id:'Deep', name:'Demo crate', number:1, dx:30,dy:20,waypoints:[[200,25],[10,25],[10,0]]},
      {item_id:'Near', number:2, dx:30,dy:20,waypoints:[[200,50],[160,50]]}
    ]
  });
  let nextId = 1, now = 1000;
  const queued = new Map();
  vm.runInNewContext(source, {
    document:{querySelectorAll:() => [{querySelector:k=>elements.get(k)}],
      createElementNS:() => new Element()},
    matchMedia:() => ({matches:reduced}),
    requestAnimationFrame: cb => { queued.set(nextId, cb); return nextId++; },
    cancelAnimationFrame: id => queued.delete(id)
  });
  const frame = count => {
    for (let i=0;i<count;i++) {
      const callbacks = [...queued.values()];
      queued.clear(); now += 16;
      for (const cb of callbacks) cb(now);
    }
  };
  return {e:k=>elements.get(`[data-${k}]`), units:elements.get('svg').children.at(-1).children,
    currentUnits:()=>elements.get('svg').children.at(-1).children, frame};
}

const p=setup(false);
assert.equal(p.e('controls').hidden,false);
p.e('next').click();
assert.equal(p.e('progress').textContent,'Moving step 1 of 2: Demo crate (Deep).');
p.frame(1);
assert.equal(p.e('next').getAttribute('aria-disabled'),'true');
p.e('next').click(); // Ignored without disabling or blurring the control.
assert.equal(p.units.length,1);
assert.equal(p.units[0].attrs.transform,'translate(200 25)');
p.frame(6);
const pausedAt=p.units[0].attrs.transform;
assert.notEqual(pausedAt,'translate(200 25)');
assert.notEqual(pausedAt,'translate(10 0)');
p.e('pause').click();
assert.match(p.e('progress').textContent,/Demo crate \(Deep\) in motion/);
p.frame(4);
assert.equal(p.units[0].attrs.transform,pausedAt);
p.e('next').click();
let observedSideways=false;
for(let i=0;i<32;i++){
  p.frame(1);
  const [x,y]=p.units[0].attrs.transform.slice(10,-1).split(' ').map(Number);
  assert(x===10||y===25);
  if(x===10&&y>0&&y<25) observedSideways=true;
}
assert(observedSideways);
assert.equal(p.units[0].attrs.transform,'translate(10 0)');
assert.equal(p.units.length,1);
p.e('play').click();
p.frame(40);
assert.equal(p.units[1].attrs.transform,'translate(160 50)');
assert.match(p.e('progress').textContent,/Step 2 of 2/);
p.e('reset').click();
assert.equal(p.currentUnits().length,0);
const reduced=setup(true);
assert.equal(reduced.e('play').textContent,'Show all steps');
reduced.e('play').click();
assert.equal(reduced.units.length,2);
assert.equal(reduced.units[0].attrs.transform,'translate(10 0)');
console.log('Checked waypoint interpolation, single step, pause/resume, reset and reduced-motion playback.');
