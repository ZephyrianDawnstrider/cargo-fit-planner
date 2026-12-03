const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {runInNewContext} = require('node:vm');
const test = require('node:test');

const script = readFileSync(path.join(__dirname, '../optimization/templates/optimization/multi_submitted_result.js'), 'utf8');
function page() {
  const edits = {}, submits = [];
  const start = {hidden: true}, status = {};
  const exports = [{disabled: false}, {disabled: false}];
  let pauses = 0;
  const result = {
    hidden: false,
    querySelectorAll(selector) {
      if (selector === '.exports button') return exports;
      if (selector === '[data-pause]') return [{disabled: false, click: () => pauses++}, {disabled: true, click: () => assert.fail('Paused player should not be clicked')}];
      assert.equal(selector, '.exports form');
      return exports.map(() => ({addEventListener(type, cb, capture) {
        assert.equal(type, 'submit');
        assert.equal(capture, true);
        submits.push(cb);
      }}));
    },
  };
  runInNewContext(script, {document: {getElementById: id => ({
    'multi-plan-form': {addEventListener: (type, cb) => { edits[type] = cb; }},
    'multi-submitted-result': result, 'multi-draft-notice': start, 'multi-draft-status': status,
  })[id]}});
  return {
    edit: (type, selector) => edits[type]({target: {matches: candidate => candidate.includes(selector)}}),
    tryExports: () => submits.map(cb => {
      let prevented = false;
      cb({preventDefault: () => { prevented = true; }});
      return prevented;
    }),
    state: () => ({resultHidden: result.hidden, noticeVisible: !start.hidden, disabled: exports.map(b => b.disabled), message: status.textContent, pauses}),
  };
}

test('fresh plan can export; disclosure state is not a change to packing data', () => {
  const p = page();
  p.edit('change', 'details summary');
  assert.deepEqual(p.tryExports(), [false, false]);
  assert.equal(p.state().resultHidden, false);
  assert.equal(p.state().noticeVisible, false);
});

test('material cargo, equipment or setting edits hide old output and block both exports', () => {
  for (const [event, target] of [
    ['input', 'textarea[name]'], ['change', 'select[name]'], ['change', 'input[name]:not([type=hidden])'],
  ]) {
    const p = page();
    p.edit(event, target);
    assert.deepEqual(p.tryExports(), [true, true]);
    assert.deepEqual(p.state().disabled, [true, true]);
    assert.equal(p.state().resultHidden, true);
    assert.equal(p.state().noticeVisible, true);
    assert.match(p.state().message, /Inputs changed.*Repack/);
    p.edit(event, target);
    assert.equal(p.state().pauses, 1);
  }
});

test('a new successful result resets the guard', () => {
  const old = page();
  old.edit('input', 'textarea[name]');
  assert.deepEqual(old.tryExports(), [true, true]);
  assert.deepEqual(page().tryExports(), [false, false]);
});

function comparison(storage = new Map(), equipment = '20std', cargo = 'fixture manifest', limit = '2') {
  const edits = {};
  const fresh = {hidden: false, querySelectorAll: () => []};
  const baseline = {hidden: true}, compare = {hidden: true}, summary = {}, status = {};
  const attributes = new Map();
  const button = {
    disabled: false,
    addEventListener: (_, cb) => button.run = cb,
    setAttribute: (name, value) => attributes.set(name, value),
    getAttribute: name => attributes.get(name),
    removeAttribute: name => attributes.delete(name),
  };
  const target = {value: '40hc'};
  let submission;
  const edit = () => edits.change.forEach(cb => cb({target: {matches: () => true}}));
  const size = {value: equipment, dispatchEvent: edit};
  const form = {
    elements: {namedItem: () => size},
    addEventListener: (type, cb) => (edits[type] ??= []).push(cb),
    reportValidity: () => true,
    requestSubmit: () => { submission = size.value; },
  };
  runInNewContext(script, {
    Event, TextEncoder, crypto: require('node:crypto').webcrypto,
    FormData: class {
      *[Symbol.iterator]() {
        yield ['container_id', size.value];
        yield ['cargo_csv', cargo];
        yield ['max_containers', limit];
        yield ['csrfmiddlewaretoken', equipment];
      }
    },
    sessionStorage: {getItem: k => storage.get(k), removeItem: k => storage.delete(k), setItem: (k, v) => storage.set(k, v)},
    document: {getElementById: id => ({
      'multi-plan-form': form, 'multi-submitted-result': fresh, 'multi-draft-notice': {}, 'multi-draft-status': {},
      'multi-size-compare': compare, 'multi-size-target': target, 'multi-size-run': button,
      'multi-size-status': status, 'multi-size-baseline': baseline, 'multi-size-baseline-summary': summary,
      'multi-size-metrics': {dataset: {equipment, used: '2', placed: '5', remaining: '1', weight: '71.5', volume: '0.811'}},
    })[id]},
  });
  return {baseline, compare, summary, status, button, fresh, edit, run: () => button.run(), submission: () => submission};
}

test('explicit compare keeps only a read-only baseline of the unchanged submitted workload', async () => {
  const storage = new Map();
  const original = comparison(storage);
  await original.run();
  assert.equal(original.submission(), '40hc');
  assert.equal(original.fresh.hidden, true);
  assert.equal(original.baseline.hidden, false);
  assert.equal([...storage.values()].join('').includes('fixture manifest'), false);
  const current = comparison(storage, '40hc');
  await new Promise(resolve => setTimeout(resolve, 30)); // WebCrypto completion.
  assert.equal(current.fresh.hidden, false);
  assert.equal(current.baseline.hidden, false);
  assert.match(current.summary.textContent, /20std.*2 candidate containers.*5 units in layouts.*1 remaining.*71.5 kg.*0.811 m³/);
  current.edit();
  assert.equal(current.baseline.hidden, true);
  assert.equal(current.fresh.hidden, true);
});

test('different cargo, different settings or a different target never display the baseline', async () => {
  for (const args of [['40hc', 'other cargo', '2'], ['40hc', 'fixture manifest', '3'], ['40std', 'fixture manifest', '2']]) {
    const storage = new Map();
    await comparison(storage).run();
    const current = comparison(storage, ...args);
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.equal(current.baseline.hidden, true);
    assert.equal(storage.size, 0);
  }
});


test('failed comparison stays keyboard-focusable and blocks repeated activation while pending', async () => {
  const storage = new Map();
  let saves = 0;
  storage.set = () => { saves++; throw new Error('Storage quota exceeded'); };
  const view = comparison(storage);
  const operation = view.run();
  assert.equal(view.button.disabled, false);
  assert.equal(view.button.getAttribute('aria-disabled'), 'true');
  await view.run();
  await operation;
  assert.equal(saves, 1);
  assert.equal(view.submission(), undefined);
  assert.equal(view.fresh.hidden, false);
  assert.equal(view.button.disabled, false);
  assert.equal(view.button.getAttribute('aria-disabled'), undefined);
  assert.match(view.status.textContent, /choose a size and repack normally/);
  await view.run();
  assert.equal(saves, 2);
});

test('mode switches keep optional freight disclosure state and clear hidden road confirmation', () => {
  const template=readFileSync(path.join(__dirname,'../optimization/templates/optimization/multi.html'),'utf8');
  const laneScript=[...template.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match=>match[1]).find(body=>body.includes('function showMode()'));
  const fields={mix_cost_scope:{value:'road'},mix_currency:{value:'USD'},
    sea_display_currency:{value:'USD'},road_quote_rate_currency:{value:'TRY'},
    road_quote_currency_confirm:{checked:true}};
  const groups=['road','sea','both'].map(laneScope=>({dataset:{laneScope}}));
  const review={hidden:false};
  let focused=false, click, change;
  const details={tagName:'DETAILS',open:false,querySelector:()=>({focus(){focused=true;}})};
  const form={elements:{namedItem:key=>fields[key]},addEventListener(type,callback){if(type==='change') change=callback;},
    querySelectorAll:selector=>selector==='[data-lane-scope]'?groups:[{value:'18000'}]};
  const document={
    getElementById:id=>({'multi-plan-form':form,'lane-costs':details,'road-currency-review':review})[id],
    querySelectorAll:()=>[{hash:'#lane-costs',addEventListener(type,callback){click=callback;}}],
  };
  runInNewContext(laneScript,{document});
  const select=value=>{fields.mix_cost_scope.value=value;change({target:{name:'mix_cost_scope'}});};
  select('sea');
  assert.equal(details.open,false);
  assert.deepEqual(groups.map(group=>group.hidden),[true,false,true]);
  assert.equal(review.hidden,true);
  assert.equal(fields.road_quote_currency_confirm.checked,false);
  click({preventDefault(){}});
  assert.equal(details.open,true);
  assert.equal(focused,true);
  select('both');
  assert.equal(details.open,true);
  assert.deepEqual(groups.map(group=>group.hidden),[false,false,false]);
  assert.equal(review.hidden,false);
});
