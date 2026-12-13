// SPDX-License-Identifier: GPL-3.0-or-later
// The part of the MSFS gauge environment that FlyByWire's compiled A32NX instruments use, written for
// A32XDisplays. The native helper owns the clock: it calls __a32x.tick() with changed values, and the
// page posts variable requests, writes and events back through webkit.messageHandlers.a32x.
(() => {
  'use strict';
  const q = new URLSearchParams(location.search);
  const boot = window.__a32xBoot || { storage: {}, config: {} };
  const native = !!(window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.a32x);
  const post = (m) => { if (native) window.webkit.messageHandlers.a32x.postMessage(m); };
  const logged = new Set();
  const log = (text) => post({ t: 'log', text: String(text).slice(0, 1500) });
  const logOnce = (key, text) => { if (!logged.has(key) && logged.size < 300) { logged.add(key); log(text || key); } };

  const fmt = (a) => (a instanceof Error ? `${a.message} ${a.stack || ''}` : typeof a === 'object' ? (() => { try { return JSON.stringify(a); } catch (e) { return String(a); } })() : String(a));
  let errorCount = 0;
  console.error = (...a) => { if (errorCount++ < 60) log('console.error ' + a.map(fmt).join(' ')); };
  console.warn = () => {};
  console.log = () => {};
  console.info = () => {};
  console.debug = () => {};
  window.addEventListener('error', (e) => { if (errorCount++ < 60) log(`error ${e.message} @${String(e.filename).split('/').pop()}:${e.lineno}:${e.colno} ${e.error && e.error.stack || ''}`); });
  window.addEventListener('unhandledrejection', (e) => { if (errorCount++ < 60) log('rejection ' + fmt(e.reason)); });

  // ---------------------------------------------------------------- variables
  const slots = new Map();   // key -> {v}
  const byGid = [];
  const lslots = new Map();  // L: name -> [slot] (all units share one value)
  let pending = [];
  let flushQueued = false;
  const flush = () => {
    flushQueued = false;
    if (pending.length) { post({ t: 'reg', keys: pending }); pending = []; }
  };
  const canonical = (name) => {
    const s = String(name);
    const m = /^([ALEPCKHO]):(.*)$/i.exec(s);
    if (!m) return 'A:' + s.toUpperCase().trim();
    const p = m[1].toUpperCase();
    return p + ':' + (p === 'L' ? m[2].trim() : m[2].toUpperCase().trim());
  };
  const isString = (unit) => /^string$/i.test(unit || '');
  const slotFor = (name, unit) => {
    const u = String(unit == null ? 'number' : unit).toLowerCase();
    const n = canonical(name);
    const key = n + '|' + u;
    let slot = slots.get(key);
    if (!slot) {
      slot = { v: isString(u) ? '' : 0, name: n, unit: u };
      slots.set(key, slot);
      if (n[0] === 'L') {
        let list = lslots.get(n);
        if (!list) lslots.set(n, (list = []));
        else slot.v = list[0].v;
        list.push(slot);
      }
      pending.push(key);
      if (!flushQueued) { flushQueued = true; Promise.resolve().then(flush); }
    }
    return slot;
  };
  const getVar = (name, unit) => {
    if (unit && /^latlonalt$/i.test(unit)) {
      return new LatLongAlt(getVar('PLANE LATITUDE', 'degrees latitude'), getVar('PLANE LONGITUDE', 'degrees longitude'), getVar('PLANE ALTITUDE', 'feet'));
    }
    return slotFor(name, unit).v;
  };
  const setVar = (name, unit, value) => {
    const n = canonical(name);
    if (n[0] === 'K') { post({ t: 'key', name: n.slice(2), v0: Number(value) || 0, v1: 0 }); return Promise.resolve(); }
    if (n[0] === 'H') { broadcast({ c: 'h', name: n.slice(2) }); return Promise.resolve(); }
    const u = String(unit == null ? 'number' : unit).toLowerCase();
    if (isString(u)) {
      slotFor(name, u).v = String(value);
      post({ t: 'sets', name: n, value: String(value) });
      return Promise.resolve();
    }
    let v = typeof value === 'boolean' ? (value ? 1 : 0) : Number(value);
    if (!Number.isFinite(v)) v = 0;
    slotFor(name, u).v = v;
    if (n[0] === 'L') for (const s of lslots.get(n)) s.v = v;
    post({ t: 'set', name: n, unit: u, value: v });
    return Promise.resolve();
  };

  const regIds = [];
  const regByKey = new Map();
  const registered = (name, unit) => {
    const key = name + '|' + unit;
    let id = regByKey.get(key);
    if (id === undefined) { id = regIds.length; regIds.push([name, unit]); regByKey.set(key, id); }
    return id;
  };
  window.SimVar = {
    GetSimVarValue: (name, unit) => getVar(name, unit),
    GetSimVarValueFast: (name, unit) => getVar(name, unit),
    SetSimVarValue: (name, unit, value) => setVar(name, unit, value),
    GetRegisteredId: (name, unit) => registered(name, unit),
    GetSimVarValueFastReg: (id) => getVar(regIds[id][0], regIds[id][1]),
    GetSimVarValueFastRegString: (id) => String(getVar(regIds[id][0], 'string')),
    GetGlobalVarValue: (name, unit) => getVar('E:' + name, unit),
    GetGameVarValue: (name, unit) => {
      if (name === 'CAMERA QUATERNION') return { x: 0, y: 0, z: 0, w: 1 };
      if (name === 'FLIGHT NAVDATA DATE RANGE') return (boot.config && boot.config.navRange) || '';
      return unit && isString(unit) ? '' : 0;
    },
    GetSimVarArrayValues: () => Promise.resolve([]),
    SimVarBatch: class { constructor() { this.names = []; } add(n, u) { this.names.push([n, u]); } getCount() { return this.names.length; } getSimVarValue() { return 0; } },
  };

  // The msfs-sdk reads registered variables through the lower-case native binding.
  const regGet = (id) => getVar(regIds[id][0], regIds[id][1]);
  window.simvar = {
    getValueReg: regGet,
    getValueReg_String: (id) => String(getVar(regIds[id][0], 'string')),
    getValue_LatLongAlt: (name) => getVar(name, 'latlonalt'),
    getValue_LatLongAltPBH: () => ({ lla: getVar('PLANE LATITUDE', 'latlonalt'), pbh: { p: 0, b: 0, h: 0 } }),
    getValue_PBH: () => ({ p: 0, b: 0, h: 0 }),
    getValue_PID_STRUCT: () => ({}),
    getValue_XYZ: () => ({ x: 0, y: 0, z: 0 }),
  };

  // ---------------------------------------------------------------- persistent storage
  const stored = new Map(Object.entries(boot.storage || {}));
  window.GetStoredData = (key) => stored.get(key) ?? '';
  window.SetStoredData = (key, value) => { stored.set(key, String(value)); post({ t: 'store', key, value: String(value) }); return value; };
  window.DeleteStoredData = (key) => { stored.delete(key); post({ t: 'store', key, value: null }); return ''; };
  window.SearchStoredData = (prefix) => [...stored].filter(([k]) => k.startsWith(prefix)).map(([key, data]) => ({ key, data }));
  window.GetDataStorage = () => ({ getData: window.GetStoredData, setData: window.SetStoredData, deleteData: window.DeleteStoredData, searchData: window.SearchStoredData });

  // ---------------------------------------------------------------- Coherent and view listeners
  const handlers = new Map();
  const on = (name, fn) => {
    let set = handlers.get(name);
    if (!set) handlers.set(name, (set = new Set()));
    const entry = { fn };
    set.add(entry);
    return { clear: () => set.delete(entry) };
  };
  const off = (name, fn) => {
    const set = handlers.get(name);
    if (!set) return;
    if (!fn) set.clear();
    else for (const e of set) if (e.fn === fn) set.delete(e);
  };
  const emit = (name, ...args) => {
    const set = handlers.get(name);
    if (!set) return;
    for (const e of [...set]) {
      try { e.fn && e.fn(...args); } catch (err) { console.error('handler ' + name, err); }
    }
  };
  const gdl = new Map();
  const broadcast = (m) => { if (native) post({ t: 'bus', m }); else setTimeout(() => window.__a32x.bus(m), 0); };

  // ---------------------------------------------------------------- navigation data (served natively)
  let navId = 0;
  const navWait = new Map();
  const navRequest = (op, args) => new Promise((resolve) => {
    const id = ++navId;
    navWait.set(id, resolve);
    post({ t: 'nav', id, op, args });
    setTimeout(() => { if (navWait.delete(id)) resolve(null); }, 8000);
  });
  const facilityEvent = { W: 'SendIntersection', V: 'SendVor', N: 'SendNdb', A: 'SendAirport' };
  const loadFacility = async (kind, icao) => {
    const key = typeof icao === 'string' ? icao : `${icao.type || kind}${String(icao.region || '').padEnd(2)}${String(icao.airport || '').padEnd(4)}${String(icao.ident || '').padEnd(5)}`;
    const fac = await navRequest('facility', { kind, icao: key });
    if (!fac) return false;
    setTimeout(() => emit(facilityEvent[kind], fac), 0);
    return true;
  };

  let searchSession = 0;
  const sessions = new Map();
  const nearest = async (sessionId, lat, lon, radius, max) => {
    const s = sessions.get(sessionId) || { type: 0, known: new Set() };
    const list = (await navRequest('nearest', { type: s.type, lat, lon, radius, max })) || [];
    const added = list.filter((i) => !s.known.has(i));
    const removed = [...s.known].filter((i) => !list.includes(i));
    s.known = new Set(list);
    const searchId = ++searchSession;
    setTimeout(() => emit('NearestSearchCompleted', { sessionId, searchId, added, removed }), 0);
    return searchId;
  };

  const setReg = (id, value) => setVar(regIds[id][0], regIds[id][1], value);
  const calls = {
    setValueReg_Number: setReg,
    setValueReg_Bool: setReg,
    setValueReg_String: setReg,
    // one WebKit view per instrument: a "shared global" is shared only within its own page
    CREATE_SHARED_GLOBAL: (name) => { window[name] ??= {}; setTimeout(() => emit('SharedGlobalAttached', name, true), 0); },
    REQUEST_SHARED_GLOBAL: (name) => { window[name] ??= {}; setTimeout(() => emit('SharedGlobalAttached', name, true), 0); },
    COMM_BUS_WASM_CALLBACK: (event, payload) => post({ t: 'commbus', name: String(event), payload: String(payload ?? '') }),
    LOAD_AIRPORT: (icao) => loadFacility('A', icao),
    LOAD_AIRPORT_FROM_STRUCT: (icao) => loadFacility('A', icao),
    LOAD_VOR: (icao) => loadFacility('V', icao),
    LOAD_VOR_FROM_STRUCT: (icao) => loadFacility('V', icao),
    LOAD_NDB: (icao) => loadFacility('N', icao),
    LOAD_NDB_FROM_STRUCT: (icao) => loadFacility('N', icao),
    LOAD_INTERSECTION: (icao) => loadFacility('W', icao),
    LOAD_INTERSECTION_FROM_STRUCT: (icao) => loadFacility('W', icao),
    // batch forms: one success flag per ident, the records follow as Send* events
    LOAD_AIRPORTS: (icaos) => Promise.all(icaos.map((i) => loadFacility('A', i))),
    LOAD_VORS: (icaos) => Promise.all(icaos.map((i) => loadFacility('V', i))),
    LOAD_NDBS: (icaos) => Promise.all(icaos.map((i) => loadFacility('N', i))),
    LOAD_INTERSECTIONS: (icaos) => Promise.all(icaos.map((i) => loadFacility('W', i))),
    SEARCH_BY_IDENT: (ident, filter, max) => navRequest('search', { ident, filter, max }).then((r) => r || []),
    SEARCH_BY_IDENT_WITH_STRUCT: (ident, filter, max) => navRequest('search', { ident, filter, max }).then((r) => r || []),
    START_NEAREST_SEARCH_SESSION: (type) => { const id = ++searchSession; sessions.set(id, { type, known: new Set() }); return id; },
    START_NEAREST_SEARCH_SESSION_WITH_STRUCT: (type) => calls.START_NEAREST_SEARCH_SESSION(type),
    SEARCH_NEAREST: nearest,
    TRIGGER_KEY_EVENT: (name, bypass, v0 = 0, v1 = 0) => post({ t: 'key', name: String(name).replace(/^K:/i, ''), v0: Number(v0) || 0, v1: Number(v1) || 0 }),
    PLAY_INSTRUMENT_SOUND: () => null,
    INTERCEPT_KEY_EVENT: () => null,
    SET_NEAREST_AIRPORT_FILTER: () => null,
    SET_NEAREST_EXTENDED_AIRPORT_FILTERS: () => null,
    SET_NEAREST_INTERSECTION_FILTER: () => null,
    SET_NEAREST_VOR_FILTER: () => null,
    SET_NEAREST_BOUNDARY_FILTER: () => null,
    FOCUS_INPUT_FIELD: () => { post({ t: 'focus', on: true }); return null; },
    UNFOCUS_INPUT_FIELD: () => { post({ t: 'focus', on: false }); return null; },
    GET_METAR_BY_IDENT: () => ({ icao: '', metarString: '' }),
    GET_METAR_BY_LATLON: () => ({ icao: '', metarString: '' }),
    GET_TAF_BY_IDENT: () => ({ icao: '', tafString: '' }),
    GET_TAF_BY_LATLON: () => ({ icao: '', tafString: '' }),
    GET_AIR_TRAFFIC: () => [],
    GET_NEAREST_AIRSPACES: () => [],
    GET_FLIGHTPLAN: () => ({ waypoints: [], activeWaypointIndex: 0, departureProcIndex: -1, arrivalProcIndex: -1, approachIndex: -1, approachTransitionIndex: -1, originRunwayIndex: -1, destinationRunwayIndex: -1, departureRunwayIndex: -1, departureEnRouteTransitionIndex: -1, arrivalEnRouteTransitionIndex: -1, departureWaypointsSize: 0, arrivalWaypointsSize: 0, isDirectTo: false, cruisingAltitude: 0 }),
  };
  window.Coherent = {
    isAttached: true,
    on, off,
    trigger: (name, ...args) => {
      if (name === 'TRIGGER_KEY_EVENT') calls.TRIGGER_KEY_EVENT(...args);
      else emit(name, ...args);
    },
    call: (name, ...args) => {
      try {
        const fn = calls[name];
        if (!fn) { logOnce('call ' + name, 'unhandled Coherent.call ' + name); return Promise.resolve(null); }
        return Promise.resolve(fn(...args));
      } catch (e) { return Promise.reject(e); }
    },
  };
  window.engine = { on, off, trigger: window.Coherent.trigger, call: window.Coherent.call };

  window.RegisterViewListener = (name, callback) => {
    const listener = {
      name,
      on: (e, fn) => on(e, fn),
      off: (e, fn) => off(e, fn),
      call: (e, ...args) => window.Coherent.call(e, ...args),
      trigger: (e, ...args) => window.Coherent.trigger(e, ...args),
      triggerToAllSubscribers: (e, ...args) => broadcast({ c: 'coherent', event: e, args }),
      send: (key, data) => broadcast({ c: 'gdl', key, data }),
      sendEvent: (key, data) => broadcast({ c: 'gdl', key, data }),
      onDataReceived: (key, fn) => {
        let set = gdl.get(key);
        if (!set) gdl.set(key, (set = []));
        set.push(fn);
        return { clear: () => { const i = set.indexOf(fn); if (i >= 0) set.splice(i, 1); } };
      },
      unregister: () => {},
    };
    if (callback) setTimeout(() => { try { callback.call(listener, listener); } catch (e) { console.error('view listener ' + name, e); } }, 0);
    return listener;
  };
  window.RegisterGenericDataListener = (callback) => window.RegisterViewListener('JS_LISTENER_GENERICDATA', callback);
  window.LaunchFlowEvent = (name, ...args) => {
    if (name === 'ON_MOUSERECT_HTMLEVENT') broadcast({ c: 'interaction', args });
  };

  // ---------------------------------------------------------------- MSFS classes and helpers
  const DEG = Math.PI / 180;
  class LatLong {
    constructor(lat = 0, long = 0) {
      if (typeof lat === 'object') { this.lat = lat.lat; this.long = lat.long ?? lat.lon; }
      else { this.lat = lat; this.long = long; }
    }
    get lon() { return this.long; }
    set lon(v) { this.long = v; }
    toDegreeString() { return `${this.lat.toFixed(4)}, ${this.long.toFixed(4)}`; }
  }
  class LatLongAlt extends LatLong {
    constructor(lat = 0, long = 0, alt = 0) {
      super(lat, long);
      this.alt = typeof lat === 'object' ? lat.alt || 0 : alt;
    }
    toLatLong() { return new LatLong(this.lat, this.long); }
  }
  window.LatLong = LatLong;
  window.LatLongAlt = LatLongAlt;
  window.LatLongAltPBH = class { constructor() { this.lla = new LatLongAlt(); this.pbh = { p: 0, b: 0, h: 0 }; } };
  window.PitchBankHeading = class { constructor(p = 0, b = 0, h = 0) { this.pitchDegree = p; this.bankDegree = b; this.headingDegree = h; } };
  window.XYZ = class { constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; } };

  const gcDistanceNm = (a, b) => {
    const p1 = a.lat * DEG, p2 = b.lat * DEG, dl = ((b.long ?? b.lon) - (a.long ?? a.lon)) * DEG;
    const h = Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(h)));
  };
  const gcHeading = (a, b) => {
    const p1 = a.lat * DEG, p2 = b.lat * DEG, dl = ((b.long ?? b.lon) - (a.long ?? a.lon)) * DEG;
    const y = Math.sin(dl) * Math.cos(p2);
    const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return (Math.atan2(y, x) / DEG + 360) % 360;
  };
  const project = (bearing, distNm, lat, lon) => {
    const d = distNm / 3440.065, b = bearing * DEG, p1 = lat * DEG;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(b));
    const l2 = lon * DEG + Math.atan2(Math.sin(b) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
    return new LatLongAlt(p2 / DEG, ((l2 / DEG + 540) % 360) - 180);
  };
  class NumberInterpolation { constructor(a = 0) { this.a = a; } }
  class Curve {
    constructor() { this.points = []; this.interpolationFunction = null; }
    add(k, v) { this.points.push([k, v]); this.points.sort((x, y) => x[0] - y[0]); }
    evaluate(t) {
      const p = this.points;
      if (!p.length) return 0;
      if (t <= p[0][0]) return p[0][1];
      for (let i = 1; i < p.length; i++) {
        if (t <= p[i][0]) {
          const f = (t - p[i - 1][0]) / (p[i][0] - p[i - 1][0] || 1);
          return this.interpolationFunction ? this.interpolationFunction(p[i - 1][1], p[i][1], f) : p[i - 1][1] + (p[i][1] - p[i - 1][1]) * f;
        }
      }
      return p[p.length - 1][1];
    }
  }
  const CurveTool = {
    NumberInterpolation: (a, b, f) => a + (b - a) * f,
    StringColorRGBInterpolation: (a, b, f) => (f < 0.5 ? a : b),
  };
  window.Avionics = {
    Curve, CurveTool, NumberInterpolation,
    Utils: {
      DEG2RAD: DEG, RAD2DEG: 1 / DEG, FEET2METER: 0.3048, METER2FEET: 3.28084,
      computeGreatCircleDistance: gcDistanceNm,
      computeDistance: gcDistanceNm,
      computeGreatCircleHeading: gcHeading,
      bearingDistanceToCoordinates: project,
      diffAngle: (a, b) => { let d = (b - a) % 360; if (d > 180) d -= 360; if (d <= -180) d += 360; return d; },
      clampAngle: (a) => ((a % 360) + 360) % 360,
      lerpAngle: (a, b, f) => { let d = (((b - a) % 360) + 540) % 360 - 180; return (a + d * f + 360) % 360; },
      formatRunway: (s) => String(s),
      make_bcd16: (v) => parseInt(String(Math.round(v / 1e4) % 10000), 16),
      make_xpndr_bcd16: (v) => parseInt(String(Math.round(v)), 16),
      make_adf_bcd32: (v) => parseInt(String(Math.round(v * 10)), 16) * 0x1000,
      make_bcd32: (v) => parseInt(String(Math.round(v / 10)), 16),
    },
    SVG: {},
  };
  const Utils = {
    Clamp: (v, a, b) => Math.min(b, Math.max(a, v)),
    Translate: (s) => (typeof s === 'string' ? s.replace(/^TT:/, '') : s),
    leadingZeros: (v, n, decimals = 0) => {
      const s = Math.abs(Number(v)).toFixed(decimals);
      const [i, d] = s.split('.');
      return (v < 0 ? '-' : '') + i.padStart(n, '0') + (d ? '.' + d : '');
    },
    generateGUID: () => 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => { const r = (Math.random() * 16) | 0; return (c === 'x' ? r : (r & 3) | 8).toString(16); }),
    SmoothLinear: (from, to, delta) => (to > from ? Math.min(to, from + delta) : Math.max(to, from - delta)),
    ts: (s) => s,
    tsx: (s) => s,
    RemoveAllChildren: (el) => { while (el && el.firstChild) el.removeChild(el.firstChild); },
  };
  window.Utils = Utils;
  window.Name_Z = { compare: (a, b) => (a === b ? 0 : a < b ? -1 : 1), isValid: (n) => !!n };
  window.RunwayDesignator = { RUNWAY_DESIGNATOR_NONE: 0, RUNWAY_DESIGNATOR_LEFT: 1, RUNWAY_DESIGNATOR_RIGHT: 2, RUNWAY_DESIGNATOR_CENTER: 3, RUNWAY_DESIGNATOR_WATER: 4, RUNWAY_DESIGNATOR_A: 5, RUNWAY_DESIGNATOR_B: 6 };
  window.GameState = { mainmenu: 0, loading: 1, briefing: 2, ingame: 3 };
  window.EmptyCallback = { Void: () => {}, Boolean: () => {} };
  // MSFS magnetic variation (east positive) at a point, from the 5 degree grid the plugin samples.
  const magVar = (lat, lon) => {
    const g = boot.config && boot.config.magvar;
    if (!g || lat === undefined) return getVar('MAGVAR', 'degrees');
    const y = Math.min(35.999, Math.max(0, (lat + 90) / 5)), x = ((((lon + 180) % 360) + 360) % 360) / 5;
    const y0 = Math.floor(y), x0 = Math.floor(x), fy = y - y0, fx = x - x0;
    const at = (r, c) => g[r * 72 + (c % 72)];
    const mix = (a, b, f) => a + (((b - a + 540) % 360) - 180) * f;
    return mix(mix(at(y0, x0), at(y0, x0 + 1), fx), mix(at(y0 + 1, x0), at(y0 + 1, x0 + 1), fx), fy);
  };
  window.Facilities = {
    getMagVar: magVar,
    getMagneticToTrue: (h, lat, lon) => h + magVar(lat, lon),
  };
  window.InputBar = { MENU_BUTTON_A: 'MENU_BUTTON_A', addButton: () => {}, removeButton: () => {} };
  const b = (n, u = 'bool') => !!getVar(n, u);
  const n = (name, u) => getVar(name, u);
  window.Simplane = {
    getAltitude: () => n('INDICATED ALTITUDE', 'feet'),
    getAltitudeAboveGround: () => n('PLANE ALT ABOVE GROUND', 'feet'),
    getAmbientTemperature: () => n('AMBIENT TEMPERATURE', 'celsius'),
    getGroundSpeed: () => n('GPS GROUND SPEED', 'knots'),
    getIndicatedSpeed: () => n('AIRSPEED INDICATED', 'knots'),
    getHeadingMagnetic: () => n('PLANE HEADING DEGREES MAGNETIC', 'degrees'),
    getIsGrounded: () => b('SIM ON GROUND'),
    getMachToKias: (m) => m * n('AIRSPEED INDICATED', 'knots') / Math.max(0.01, n('AIRSPEED MACH', 'mach')),
    getPressureValue: (units = 'inches of mercury') => n('KOHLSMAN SETTING HG:1', units),
    getPressureSelectedMode: () => (b('L:XMLVAR_Baro1_ForcedToSTD') || n('L:XMLVAR_Baro1_Mode', 'number') === 0 ? 'STD' : ''),
    getAutoPilotAirspeedHoldValue: () => n('AUTOPILOT AIRSPEED HOLD VAR', 'knots'),
    getAutoPilotAirspeedManaged: () => n('AUTOPILOT SPEED SLOT INDEX', 'number') === 2,
    getAutoPilotAirspeedSelected: () => n('AUTOPILOT SPEED SLOT INDEX', 'number') === 1,
    getAutoPilotAltitudeManaged: () => n('AUTOPILOT ALTITUDE SLOT INDEX', 'number') === 2,
    getAutoPilotHeadingManaged: () => n('AUTOPILOT HEADING SLOT INDEX', 'number') === 2,
    getAutoPilotDisplayedAltitudeLockValue: (u = 'feet') => n('AUTOPILOT ALTITUDE LOCK VAR:3', u),
    getAutoPilotSelectedAltitudeLockValue: (u = 'feet') => n('AUTOPILOT ALTITUDE LOCK VAR:1', u),
    getAutoPilotFLCActive: () => b('AUTOPILOT FLIGHT LEVEL CHANGE'),
    getAutoPilotFlightDirectorActive: (i = 1) => b('AUTOPILOT FLIGHT DIRECTOR ACTIVE:' + i),
    getAutoPilotGlideslopeHold: () => b('AUTOPILOT GLIDESLOPE HOLD'),
    getAutoPilotMachHoldValue: () => n('AUTOPILOT MACH HOLD VAR', 'number'),
    getAutoPilotMachModeActive: () => b('AUTOPILOT MANAGED SPEED IN MACH'),
    getGreenDotSpeed: () => n('L:A32NX_SPEEDS_GD', 'number'),
  };

  const diffText = (el, v) => { if (el && el.textContent !== String(v)) el.textContent = v; };
  const diffAttr = (el, a, v) => { if (el && el.getAttribute(a) !== String(v)) el.setAttribute(a, v); };
  window.diffAndSetText = diffText;
  window.diffAndSetHTML = (el, v) => { if (el && el.innerHTML !== String(v)) el.innerHTML = v; };
  window.diffAndSetAttribute = diffAttr;
  window.diffAndSetStyle = (el, p, v) => { if (el && el.style[p] !== String(v)) el.style[p] = v; };
  window.diffAndSetProperty = (el, p, v) => { if (el && el.style.getPropertyValue(p) !== String(v)) el.style.setProperty(p, v); };
  window.Avionics.Utils.diffAndSet = diffText;
  window.Avionics.Utils.diffAndSetAttribute = diffAttr;

  // ---------------------------------------------------------------- instruments
  let tag = null;
  const instruments = [];
  class BaseInstrument extends HTMLElement {
    constructor() {
      super();
      this.hasBeenInitialized = false;
      this.isStarted = false;
      this._deltaTime = 0;
      this._gameState = 0;
      this.urlConfig = { index: null, style: null };
      this.frameCount = 0;
    }
    connectedCallback() {
      const url = this.getAttribute('url') || '';
      const idx = new URLSearchParams(url.split('?')[1] || '').get('Index');
      this.instrumentIndex = idx ? Number(idx) : 1;
      this.urlConfig.index = this.instrumentIndex;
      const tpl = document.getElementById(this.templateID);
      if (tpl) this.innerHTML = tpl.textContent || tpl.innerHTML;
      this.startTime = Date.now();
    }
    disconnectedCallback() {}
    get templateID() { return ''; }
    get instrumentIdentifier() { return this.templateID; }
    get isInteractive() { return false; }
    get deltaTime() { return this._deltaTime; }
    get gameState() { return this._gameState; }
    set gameState(v) { this._gameState = v; }
    get isBootProcedureComplete() { return true; }
    getGameState() { return window.GameState.ingame; }
    getChildById(id) { return this.querySelector('#' + CSS.escape(id)); }
    getChildrenById(id) { return [...this.querySelectorAll('#' + CSS.escape(id))]; }
    getChildrenByClassName(c) { return [...this.getElementsByClassName(c)]; }
    getChildrenByTagName(t) { return [...this.getElementsByTagName(t)]; }
    Init() {}
    Update() {}
    onInteractionEvent() {}
    onFlightStart() {}
    onGameStateChanged() {}
    onSoundEnd() {}
    onShutDown() {}
    onPowerOn() {}
    beforeUpdate() {}
    afterUpdate() {}
    reboot() {}
    requestCall(fn) { setTimeout(fn, 0); }
    doUpdate(dt) {
      this._deltaTime = dt;
      if (!this.hasBeenInitialized) {
        this.hasBeenInitialized = true;
        this.Init();
        const old = this._initialGameState ?? 0;
        this._initialGameState = window.GameState.ingame;
        this.onGameStateChanged(old, window.GameState.ingame);
        this.onFlightStart();
        this.isStarted = true;
      }
      this.frameCount++;
      this.Update();
    }
  }
  window.BaseInstrument = BaseInstrument;
  window.TemplateElement = class extends HTMLElement { connectedCallback() {} };
  window.UIElement = window.TemplateElement;
  window.registerInstrument = (name, cls) => { tag = name; customElements.define(name, cls); };
  window.registerLivery = () => {};
  window.checkAutoload = () => {};

  // WebKit holds back animation frames of an off-screen window, so the native tick drives them.
  const frames = new Map();
  let frameId = 0;
  window.requestAnimationFrame = (fn) => { frames.set(++frameId, fn); return frameId; };
  window.cancelAnimationFrame = (id) => frames.delete(id);

  // ---------------------------------------------------------------- native interface
  let last = performance.now();
  let instrument = null;
  let releaseReady;
  const ready = new Promise((r) => { releaseReady = r; });
  if (!native) releaseReady();

  window.__a32x = {
    ready,
    log,
    logOnce,
    instrumentTag: () => tag,
    started(el) { instrument = el; instruments.push(el); post({ t: 'loaded' }); },
    go() { releaseReady(); },
    map(list) {
      for (let i = 0; i < list.length; i += 2) byGid[list[i + 1]] = slots.get(list[i]);
    },
    tick(updates) {
      for (let i = 0; i < updates.length; i += 2) {
        const slot = byGid[updates[i]];
        if (slot) slot.v = updates[i + 1];
      }
      const now = performance.now();
      const dt = Math.min(1000, now - last);
      last = now;
      for (const el of instruments) {
        try { el.doUpdate(dt); } catch (e) { if (errorCount++ < 60) console.error('Update', e); }
      }
      const batch = [...frames.values()];
      frames.clear();
      for (const fn of batch) {
        try { fn(now); } catch (e) { if (errorCount++ < 60) console.error('frame', e); }
      }
      flush();
    },
    hevent(name) {
      for (const el of instruments) {
        try { el.onInteractionEvent([name]); } catch (e) { console.error('H ' + name, e); }
      }
      emit('OnInteractionEvent', document.getElementById('panel'), [name]);
    },
    bus(m) {
      if (m.c === 'coherent') emit(m.event, ...(m.args || []));
      else if (m.c === 'gdl') for (const fn of [...(gdl.get(m.key) || [])]) { try { fn(m.data); } catch (e) { console.error('gdl ' + m.key, e); } }
      else if (m.c === 'interaction') {
        emit('OnInteractionEvent', document.getElementById('panel'), m.args || []);
        for (const el of instruments) { try { el.onInteractionEvent(m.args || []); } catch (e) { console.error(e); } }
      } else if (m.c === 'h') window.__a32x.hevent(m.name);
    },
    commbus(name, payload) { emit(name, payload); },
    stored(key, value) { if (value === null) stored.delete(key); else stored.set(key, value); },
    navResult(id, result) { const fn = navWait.get(id); if (fn) { navWait.delete(id); fn(result); } },
    mouse(type, x, y) {
      const el = document.elementFromPoint(x, y) || document.body;
      const base = { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0, buttons: type === 2 ? 0 : 1, view: window };
      const send = (ctor, name, extra) => el.dispatchEvent(new ctor(name, { ...base, ...extra }));
      if (type === 0) {
        window.__a32xDown = el;
        send(MouseEvent, 'mouseover'); send(MouseEvent, 'mouseenter');
        send(PointerEvent, 'pointerdown', { pointerId: 1, pointerType: 'mouse', isPrimary: true });
        send(MouseEvent, 'mousedown');
      } else if (type === 1) {
        send(PointerEvent, 'pointermove', { pointerId: 1, pointerType: 'mouse', isPrimary: true });
        send(MouseEvent, 'mousemove');
      } else if (type === 2) {
        send(PointerEvent, 'pointerup', { pointerId: 1, pointerType: 'mouse', isPrimary: true });
        send(MouseEvent, 'mouseup');
        if (window.__a32xDown === el || (window.__a32xDown && window.__a32xDown.contains(el))) send(MouseEvent, 'click');
      }
    },
    wheel(x, y, clicks) {
      const el = document.elementFromPoint(x, y) || document.body;
      el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: x, clientY: y, deltaY: -clicks * 60 }));
      let scroller = el;
      while (scroller && !(scroller.scrollHeight > scroller.clientHeight && /(auto|scroll)/.test(getComputedStyle(scroller).overflowY))) scroller = scroller.parentElement;
      if (scroller) scroller.scrollTop -= clicks * 60;
    },
    key(k) {
      const el = document.activeElement && document.activeElement !== document.body ? document.activeElement : document.body;
      const send = (name) => el.dispatchEvent(new KeyboardEvent(name, { bubbles: true, key: k, keyCode: k === 'Enter' ? 13 : k === 'Backspace' ? 8 : k.length === 1 ? k.toUpperCase().charCodeAt(0) : 0 }));
      send('keydown');
      if (k.length === 1) send('keypress');
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
        const proto = el instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
        const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
        if (k === 'Backspace') set.call(el, el.value.slice(0, -1));
        else if (k.length === 1) set.call(el, el.value + k);
        else if (k === 'Enter') el.blur();
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }
      send('keyup');
    },
    stats: () => ({ vars: slots.size, frames: instrument ? instrument.frameCount : 0, errors: errorCount }),
  };
  if (q.get('page')) post({ t: 'boot' });
})();
