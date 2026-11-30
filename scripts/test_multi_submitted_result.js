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
