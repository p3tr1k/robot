import importlib
import os
import shutil
import subprocess
from html.parser import HTMLParser

import pytest


EXPECTED_ACTIONS = {
    "cam_up",
    "cam_down",
    "cam_left",
    "cam_right",
    "cam_center",
    "forward",
    "backward",
    "left",
    "right",
    "rotate_left",
    "rotate_right",
    "arm_up",
    "arm_down",
    "elbow_up",
    "elbow_down",
    "wrist_up",
    "wrist_down",
    "grip_open",
    "grip_close",
}


class _IndexHTMLInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.data_actions = set()
        self.scripts = []
        self._in_script = False
        self._script_buf = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if "id" in attr_map:
            self.ids.add(attr_map["id"])
        if "data-action" in attr_map:
            self.data_actions.add(attr_map["data-action"])
        if tag == "script":
            self._in_script = True
            self._script_buf = []

    def handle_data(self, data):
        if self._in_script:
            self._script_buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._script_buf))
            self._in_script = False
            self._script_buf = []


def _get_index_html(mock_rpi_hardware):
    app = importlib.import_module("app")
    client = app.create_app().test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def _extract_main_script(html: str) -> str:
    inspector = _IndexHTMLInspector()
    inspector.feed(html)
    assert inspector.scripts, "index.html musí obsahovať <script>"
    return inspector.scripts[-1]


# --------------------------------------------------------------------------- #
# 1. HTML / kontraktové a Flask integračné testy
# --------------------------------------------------------------------------- #


def test_index_html_step5_structure_and_contracts(mock_rpi_hardware):
    html = _get_index_html(mock_rpi_hardware)
    inspector = _IndexHTMLInspector()
    inspector.feed(html)

    assert EXPECTED_ACTIONS.issubset(inspector.data_actions)
    for required_id in ("parkBtn", "releaseBtn", "stopBtn", "statusToast", "distanceValue"):
        assert required_id in inspector.ids

    assert "touch-action: none;" in html
    assert "setInterval" not in html
    assert "AbortController" in html
    assert "pointerdown" in html
    assert "pointerup" in html
    assert "pointercancel" in html
    assert "lostpointercapture" in html
    assert "REPEAT_INTERVAL_MS = 100" in html
    assert "arm_not_parked" in html
    assert "obstacle_ahead" in html
    assert "busy" in html
    assert "response.status === 409" in html
    assert "parkArm()" in html
    assert "alert(" not in html
    assert "/command/arm_stop" in html
    assert "requestServoStop" in html

    # Staré touch/mouse listenery nesmú ostať
    for legacy_event in ("'mousedown'", "'mouseup'", "'mouseleave'", "'touchstart'", "'touchend'", "'touchcancel'"):
        assert legacy_event not in html


def test_flask_command_contracts_for_ui(mock_rpi_hardware, monkeypatch):
    app = importlib.import_module("app")
    arm = importlib.import_module("arm")
    ultrasonic = importlib.import_module("ultrasonic")
    motors = importlib.import_module("motors")
    client = app.create_app().test_client()

    # 409 arm_not_parked
    monkeypatch.setattr(arm, "is_parking", lambda: False)
    monkeypatch.setattr(arm, "is_parked", lambda: False)
    resp = client.post("/command/forward", json={"speed": 80})
    assert resp.status_code == 409
    assert resp.get_json()["status"] == "arm_not_parked"

    # 409 obstacle_ahead s distance_cm
    monkeypatch.setattr(arm, "is_parked", lambda: True)
    monkeypatch.setattr(ultrasonic, "is_forward_blocked", lambda: True)
    monkeypatch.setattr(ultrasonic, "get_distance_cm", lambda: 14.5)
    monkeypatch.setattr(motors, "stop_if_forward", lambda: None)
    resp = client.post("/command/forward", json={"speed": 80})
    assert resp.status_code == 409
    body = resp.get_json()
    assert body["status"] == "obstacle_ahead"
    assert body["distance_cm"] == 14.5

    # 409 busy
    monkeypatch.setattr(arm, "is_parking", lambda: True)
    resp = client.post("/command/forward", json={"speed": 80})
    assert resp.status_code == 409
    assert resp.get_json()["status"] == "busy"

    # 200 /command/arm_stop (nezastavuje motory ani neuvoľňuje servá)
    arm_stop_called = []
    motor_stop_called = []
    monkeypatch.setattr(arm, "stop_manual_move", lambda *a, **kw: arm_stop_called.append(True))
    monkeypatch.setattr(motors, "stop", lambda: motor_stop_called.append(True))
    resp = client.post("/command/arm_stop")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "success"
    assert len(arm_stop_called) == 1
    assert motor_stop_called == []

    # 200 aborted pri park_arm
    monkeypatch.setattr(arm, "try_begin_park", lambda: True)
    monkeypatch.setattr(motors, "stop", lambda: None)
    monkeypatch.setattr(arm, "park_arm", lambda _prelocked=False: "aborted")
    resp = client.post("/command/park_arm")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "aborted"

    # 500 JSON pri chybe
    def _boom():
        raise RuntimeError("sim error")

    monkeypatch.setattr(arm, "is_parking", lambda: False)
    monkeypatch.setattr(arm, "try_begin_park", _boom)
    resp = client.post("/command/park_arm")
    assert resp.status_code == 500
    body = resp.get_json()
    assert body["status"] == "error"
    assert "sim error" in body["message"]


# --------------------------------------------------------------------------- #
# 2. Behaviorálne JS testy v Node.js vm
# --------------------------------------------------------------------------- #


NODE_HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');

const SCRIPT_CODE = process.env.ROBOT_SCRIPT;

function makeClassList() {
  const set = new Set();
  return {
    add: (...cls) => cls.forEach(c => set.add(c)),
    remove: (...cls) => cls.forEach(c => set.delete(c)),
    contains: (c) => set.has(c),
    _set: set,
  };
}

function makeElement(tag, id = '', dataAction = null, initialClasses = []) {
  const listeners = new Map();
  const classList = makeClassList();
  initialClasses.forEach(c => classList.add(c));
  const el = {
    tagName: tag.toUpperCase(),
    id,
    dataset: dataAction ? { action: dataAction } : {},
    classList,
    className: initialClasses.join(' '),
    style: {},
    disabled: false,
    textContent: '',
    innerText: '',
    value: '',
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      const fns = listeners.get(evt.type) || [];
      for (const fn of fns) fn(evt);
    },
    setPointerCapture() {},
  };
  return el;
}

function makeFakeResponse(status, jsonObj) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => jsonObj,
  };
}

function createEnv(fetchImpl) {
  let now = 0;
  let nextTimerId = 1;
  const timers = new Map(); // id -> { fn, at }

  function setTimeoutFake(fn, ms = 0) {
    const id = nextTimerId++;
    timers.set(id, { fn, at: now + Math.max(0, ms) });
    return id;
  }
  function clearTimeoutFake(id) {
    timers.delete(id);
  }
  async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i++) {
      await Promise.resolve();
    }
  }
  async function advanceBy(ms) {
    await flushMicrotasks();
    const target = now + ms;
    while (true) {
      let earliest = null;
      for (const [id, t] of timers.entries()) {
        if (t.at <= target && (!earliest || t.at < earliest.at || (t.at === earliest.at && id < earliest.id))) {
          earliest = { id, ...t };
        }
      }
      if (!earliest) break;
      timers.delete(earliest.id);
      now = earliest.at;
      earliest.fn();
      await flushMicrotasks();
    }
    now = target;
    await flushMicrotasks();
  }

  const actions = [
    'cam_up', 'cam_down', 'cam_left', 'cam_right', 'cam_center',
    'forward', 'backward', 'left', 'right',
    'rotate_left', 'rotate_right', 'arm_up', 'arm_down',
    'elbow_up', 'elbow_down', 'wrist_up', 'wrist_down',
    'grip_open', 'grip_close',
  ];
  const actionButtons = actions.map(a => makeElement('button', '', a, ['action-btn']));
  const btnByAction = Object.fromEntries(actionButtons.map(b => [b.dataset.action, b]));

  const parkBtn = makeElement('button', 'parkBtn', null, ['release-btn', 'park-btn']);
  parkBtn.innerText = '🅿️';
  const releaseBtn = makeElement('button', 'releaseBtn', null, ['release-btn']);
  releaseBtn.innerText = '⚠️';
  const stopBtn = makeElement('button', 'stopBtn', null, ['d-btn', 'stop-center-btn']);
  const statusToast = makeElement('div', 'statusToast');
  statusToast.style.display = 'none';
  const distanceValue = makeElement('span', 'distanceValue');
  distanceValue.textContent = '--';
  const speedSlider = makeElement('input', 'speedSlider');
  speedSlider.value = '80';

  const byId = {
    parkBtn,
    releaseBtn,
    stopBtn,
    statusToast,
    distanceValue,
    speedSlider,
  };

  const docListeners = new Map();
  const winListeners = new Map();

  const document = {
    hidden: false,
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => {
      if (sel === '.park-btn') return parkBtn;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === '.action-btn') return actionButtons;
      if (sel === '.action-btn.active') return actionButtons.filter(b => b.classList.contains('active'));
      return [];
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of (docListeners.get(evt.type) || [])) fn(evt);
    },
  };

  const window = {
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of (winListeners.get(evt.type) || [])) fn(evt);
    },
  };

  const confirms = [];
  const alerts = [];
  let confirmResult = true;

  const sandbox = {
    window,
    document,
    fetch: fetchImpl,
    setTimeout: setTimeoutFake,
    clearTimeout: clearTimeoutFake,
    AbortController,
    confirm: (msg) => { confirms.push(msg); return confirmResult; },
    alert: (msg) => { alerts.push(msg); },
    console: { log() {}, error() {}, warn() {} },
    Number,
    Set,
    Map,
    Array,
    Boolean,
    Promise,
    JSON,
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SCRIPT_CODE, sandbox);

  function pointerEvent(type, pointerId, pointerType = 'touch', button = 0) {
    return {
      type,
      pointerId,
      pointerType,
      button,
      cancelable: true,
      preventDefault() {},
    };
  }

  return {
    sandbox,
    document,
    window,
    btnByAction,
    parkBtn,
    releaseBtn,
    stopBtn,
    statusToast,
    distanceValue,
    confirms,
    alerts,
    setConfirmResult: (v) => { confirmResult = v; },
    advanceBy,
    flushMicrotasks,
    pointerEvent,
  };
}

async function runTests() {
  // 1) Oddelenie ramena/kamery od jazdy: 100 ms opakovanie, arm_stop pri pustení, 0x /command/stop
  {
    const calls = [];
    const env = createEnv(async (url) => {
      calls.push(url);
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 42.3 });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    env.btnByAction.arm_up.dispatchEvent(env.pointerEvent('pointerdown', 1));
    await env.advanceBy(250);
    env.btnByAction.arm_up.dispatchEvent(env.pointerEvent('pointerup', 1));
    await env.advanceBy(150);

    const armCalls = calls.filter(u => u === '/command/arm_up').length;
    const armStopCalls = calls.filter(u => u === '/command/arm_stop').length;
    const stopCalls = calls.filter(u => u === '/command/stop').length;
    assert.equal(armCalls, 3, `arm_up expected 3 calls (0, 100, 200ms), got ${armCalls}`);
    assert.equal(armStopCalls, 1, 'releasing arm_up must send /command/arm_stop');
    assert.equal(stopCalls, 0, 'releasing arm_up must never send /command/stop');

    env.btnByAction.cam_left.dispatchEvent(env.pointerEvent('pointerdown', 2));
    await env.advanceBy(220);
    env.btnByAction.cam_left.dispatchEvent(env.pointerEvent('pointerup', 2));
    await env.advanceBy(150);
    assert.equal(calls.filter(u => u === '/command/cam_left').length, 3);
    assert.equal(calls.filter(u => u === '/command/arm_stop').length, 2, 'releasing cam_left must send /command/arm_stop');
    assert.equal(calls.filter(u => u === '/command/stop').length, 0);
  }

  // 2) Multi-touch nezávislosť (cam_left + forward súčasne)
  {
    const calls = [];
    const env = createEnv(async (url) => {
      calls.push(url);
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 50 });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    env.btnByAction.cam_left.dispatchEvent(env.pointerEvent('pointerdown', 10));
    env.btnByAction.forward.dispatchEvent(env.pointerEvent('pointerdown', 11));
    await env.advanceBy(120);

    assert.ok(calls.includes('/command/cam_left'));
    assert.ok(calls.includes('/command/forward'));

    // Pustenie cam_left pošle iba arm_stop a nesmie zastaviť jazdu
    env.btnByAction.cam_left.dispatchEvent(env.pointerEvent('pointerup', 10));
    await env.advanceBy(120);
    assert.equal(calls.filter(u => u === '/command/arm_stop').length, 1);
    assert.equal(calls.filter(u => u === '/command/stop').length, 0);

    // Pustenie forward pošle práve jeden stop (a žiaden ďalší arm_stop)
    env.btnByAction.forward.dispatchEvent(env.pointerEvent('pointerup', 11));
    await env.flushMicrotasks();
    assert.equal(calls.filter(u => u === '/command/stop').length, 1);
    assert.equal(calls.filter(u => u === '/command/arm_stop').length, 1);
  }

  // 3) Jednorazové akcie (cam_center, grip_open, grip_close): podržanie 500 ms -> 1 request, 0 stop, 0 arm_stop
  {
    for (const action of ['cam_center', 'grip_open', 'grip_close']) {
      const calls = [];
      const env = createEnv(async (url) => {
        calls.push(url);
        if (url === '/distance') return makeFakeResponse(200, { distance_cm: 40 });
        return makeFakeResponse(200, { status: 'success' });
      });
      await env.flushMicrotasks();

      env.btnByAction[action].dispatchEvent(env.pointerEvent('pointerdown', 20));
      await env.advanceBy(500);
      env.btnByAction[action].dispatchEvent(env.pointerEvent('pointerup', 20));
      await env.advanceBy(200);

      assert.equal(calls.filter(u => u === `/command/${action}`).length, 1, `${action} must fire once`);
      assert.equal(calls.filter(u => u === '/command/stop').length, 0, `${action} must not send stop`);
      assert.equal(calls.filter(u => u === '/command/arm_stop').length, 0, `${action} must not send arm_stop`);
    }
  }

  // 4) Garantované poradie stop po letiacom forward
  {
    const events = [];
    let resolveForward;
    const env = createEnv(async (url) => {
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 60 });
      events.push(url);
      if (url === '/command/forward') {
        return new Promise(r => { resolveForward = () => r(makeFakeResponse(200, { status: 'success' })); });
      }
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    env.btnByAction.forward.dispatchEvent(env.pointerEvent('pointerdown', 30));
    await env.flushMicrotasks();
    // forward letí; pustíme ho
    env.btnByAction.forward.dispatchEvent(env.pointerEvent('pointerup', 30));
    await env.flushMicrotasks();
    assert.equal(events.filter(e => e === '/command/stop').length, 1, 'immediate stop while forward in flight');

    // teraz dobehne forward 200 -> musí nasledovať poistný stop
    resolveForward();
    await env.flushMicrotasks();
    assert.equal(events.filter(e => e === '/command/stop').length, 2, 'trailing stop after in-flight forward');

    // ak nič neletí, requestDriveStop pošle iba 1 stop
    const before = events.filter(e => e === '/command/stop').length;
    env.sandbox.requestDriveStop();
    await env.flushMicrotasks();
    assert.equal(events.filter(e => e === '/command/stop').length, before + 1);
  }

  // 4b) Garantované poradie arm_stop po letiacom arm_up
  {
    const events = [];
    let resolveArmUp;
    const env = createEnv(async (url) => {
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 60 });
      events.push(url);
      if (url === '/command/arm_up') {
        return new Promise(r => { resolveArmUp = () => r(makeFakeResponse(200, { status: 'success' })); });
      }
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    env.btnByAction.arm_up.dispatchEvent(env.pointerEvent('pointerdown', 31));
    await env.flushMicrotasks();
    // arm_up letí; pustíme ho
    env.btnByAction.arm_up.dispatchEvent(env.pointerEvent('pointerup', 31));
    await env.flushMicrotasks();
    assert.equal(events.filter(e => e === '/command/arm_stop').length, 1, 'immediate arm_stop while arm_up in flight');
    assert.equal(events.filter(e => e === '/command/stop').length, 0);

    // teraz dobehne arm_up 200 -> musí nasledovať poistný trailing arm_stop
    resolveArmUp();
    await env.flushMicrotasks();
    assert.equal(events.filter(e => e === '/command/arm_stop').length, 2, 'trailing arm_stop after in-flight arm_up');
    assert.equal(events.filter(e => e === '/command/stop').length, 0);
  }

  // 5) Strata fokusu počas jazdy pošle stop; počas ramena pošle arm_stop; v kľude nič
  {
    const calls = [];
    const env = createEnv(async (url) => {
      calls.push(url);
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 55 });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    // v kľude žiadny stop ani arm_stop
    env.window.dispatchEvent({ type: 'blur' });
    env.window.dispatchEvent({ type: 'pagehide' });
    env.document.hidden = true;
    env.document.dispatchEvent({ type: 'visibilitychange' });
    await env.flushMicrotasks();
    assert.equal(calls.filter(u => u === '/command/stop').length, 0);
    assert.equal(calls.filter(u => u === '/command/arm_stop').length, 0);

    // počas jazdy každý z eventov pošle stop
    for (const trigger of [
      () => env.window.dispatchEvent({ type: 'blur' }),
      () => env.window.dispatchEvent({ type: 'pagehide' }),
      () => { env.document.hidden = true; env.document.dispatchEvent({ type: 'visibilitychange' }); },
    ]) {
      const before = calls.filter(u => u === '/command/stop').length;
      env.btnByAction.forward.dispatchEvent(env.pointerEvent('pointerdown', 40));
      await env.flushMicrotasks();
      trigger();
      await env.flushMicrotasks();
      assert.ok(calls.filter(u => u === '/command/stop').length > before);
      env.document.hidden = false;
    }

    // počas ramena (arm_up) každý z eventov pošle arm_stop (bez /command/stop)
    const stopBeforeServo = calls.filter(u => u === '/command/stop').length;
    for (const trigger of [
      () => env.window.dispatchEvent({ type: 'blur' }),
      () => env.window.dispatchEvent({ type: 'pagehide' }),
      () => { env.document.hidden = true; env.document.dispatchEvent({ type: 'visibilitychange' }); },
    ]) {
      const before = calls.filter(u => u === '/command/arm_stop').length;
      env.btnByAction.arm_up.dispatchEvent(env.pointerEvent('pointerdown', 41));
      await env.flushMicrotasks();
      trigger();
      await env.flushMicrotasks();
      assert.ok(calls.filter(u => u === '/command/arm_stop').length > before);
      env.document.hidden = false;
    }
    assert.equal(calls.filter(u => u === '/command/stop').length, stopBeforeServo);
  }

  // 6) Dvojklik guard na parkArm() + HTTP 500 -> '❌' + releaseBtn/stopBtn odomknuté
  {
    let parkCalls = 0;
    let resolvePark;
    const env = createEnv(async (url) => {
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 30 });
      if (url === '/command/park_arm') {
        parkCalls += 1;
        return new Promise(r => { resolvePark = () => r(makeFakeResponse(500, { status: 'error', message: 'boom' })); });
      }
      return makeFakeResponse(200, { status: 'success' });
    });
    await env.flushMicrotasks();

    env.sandbox.parkArm();
    env.sandbox.parkArm(); // dvojklik musí byť ignorovaný
    await env.flushMicrotasks();
    assert.equal(parkCalls, 1);
    assert.equal(env.parkBtn.disabled, true);
    assert.equal(env.releaseBtn.disabled, false);
    assert.equal(env.stopBtn.disabled, false);

    resolvePark();
    await env.flushMicrotasks();
    assert.equal(env.parkBtn.innerText, '❌');
    assert.equal(env.parkBtn.disabled, false);
  }

  // 7) Obsluha 409: arm_not_parked, obstacle_ahead, busy
  {
    // arm_not_parked -> 1x confirm -> parkArm()
    const calls = [];
    const env1 = createEnv(async (url) => {
      calls.push(url);
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 30 });
      if (url === '/command/forward') return makeFakeResponse(409, { status: 'arm_not_parked', message: 'Rameno nie je zaparkované.' });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env1.flushMicrotasks();
    env1.setConfirmResult(true);
    env1.btnByAction.forward.dispatchEvent(env1.pointerEvent('pointerdown', 50));
    await env1.flushMicrotasks();
    assert.equal(env1.confirms.length, 1);
    assert.ok(calls.includes('/command/park_arm'));

    // obstacle_ahead -> bez confirm/alert + statusToast s distance_cm
    const env2 = createEnv(async (url) => {
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 12.3 });
      if (url === '/command/forward') return makeFakeResponse(409, { status: 'obstacle_ahead', distance_cm: 12.3 });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env2.flushMicrotasks();
    env2.btnByAction.forward.dispatchEvent(env2.pointerEvent('pointerdown', 51));
    await env2.flushMicrotasks();
    assert.equal(env2.confirms.length, 0);
    assert.equal(env2.alerts.length, 0);
    assert.equal(env2.statusToast.style.display, 'block');
    assert.ok(env2.statusToast.textContent.includes('12.3'));

    // busy -> bez confirm/alert + statusToast
    const env3 = createEnv(async (url) => {
      if (url === '/distance') return makeFakeResponse(200, { distance_cm: 20 });
      if (url === '/command/forward') return makeFakeResponse(409, { status: 'busy', message: 'Prebieha parkovanie.' });
      return makeFakeResponse(200, { status: 'success' });
    });
    await env3.flushMicrotasks();
    env3.btnByAction.forward.dispatchEvent(env3.pointerEvent('pointerdown', 52));
    await env3.flushMicrotasks();
    assert.equal(env3.confirms.length, 0);
    assert.equal(env3.alerts.length, 0);
    assert.equal(env3.statusToast.style.display, 'block');
    assert.ok(env3.statusToast.textContent.includes('parkovanie'));
  }

  // 8) Polling /distance: abort po 2000 ms, distanceValue '--', žiadne paralelné requesty
  {
    let activeCount = 0;
    let maxActive = 0;
    let abortedSeen = false;
    const env = createEnv((url, opts) => {
      if (url === '/distance') {
        activeCount += 1;
        if (activeCount > maxActive) maxActive = activeCount;
        return new Promise((resolve, reject) => {
          opts.signal.addEventListener('abort', () => {
            abortedSeen = true;
            activeCount -= 1;
            const err = new Error('aborted');
            err.name = 'AbortError';
            reject(err);
          });
        });
      }
      return Promise.resolve(makeFakeResponse(200, { status: 'success' }));
    });
    await env.flushMicrotasks();
    await env.advanceBy(2100);
    assert.equal(abortedSeen, true, 'distance fetch must abort after 2000ms');
    assert.equal(env.distanceValue.textContent, '--');
    assert.equal(maxActive, 1, 'distance polling must not overlap requests');
  }

  console.log('ALL_NODE_TESTS_PASSED');
}

runTests().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js nie je dostupný")
def test_gamepad_js_behavior_in_node(mock_rpi_hardware):
    html = _get_index_html(mock_rpi_hardware)
    script = _extract_main_script(html)

    env = os.environ.copy()
    env["ROBOT_SCRIPT"] = script

    proc = subprocess.run(
        ["node", "-e", NODE_HARNESS],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_NODE_TESTS_PASSED" in proc.stdout
