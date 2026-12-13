// SPDX-License-Identifier: GPL-3.0-or-later
// Loads one instrument the way an MSFS virtual cockpit does: template and script imports from its
// HTML file, then one element of the registered custom tag inside <vcockpit-panel>.
(async () => {
  const ROOT = '/Pages/VCockpit/Instruments/';
  const q = new URLSearchParams(location.search);
  const page = q.get('page');
  const index = q.get('index') || '1';
  const log = (t) => window.__a32x.log(t);
  const addScript = (src) => new Promise((done) => {
    const s = document.createElement('script');
    s.src = src;
    s.onload = () => done(true);
    s.onerror = () => { log('script missing: ' + src); done(false); };
    document.head.appendChild(s);
  });
  const addCss = (href) => new Promise((done) => {
    const l = document.createElement('link');
    l.rel = 'stylesheet'; l.href = href;
    l.onload = l.onerror = () => done();
    document.head.appendChild(l);
  });
  try {
    await window.__a32x.ready;
    const text = await (await fetch(ROOT + page)).text();
    const doc = new DOMParser().parseFromString('<!DOCTYPE html><body>' + text, 'text/html');
    for (const tpl of doc.querySelectorAll('script[type="text/html"][id]')) {
      document.body.appendChild(document.importNode(tpl, true));
    }
    for (const node of doc.querySelectorAll('link[rel="stylesheet"], script[import-script]')) {
      if (node.tagName === 'LINK') await addCss(node.getAttribute('href'));
      else {
        const src = node.getAttribute('import-script');
        if (src.endsWith('/dataStorage.js')) continue;   // provided by the shim
        await addScript(src);
      }
    }
    const tag = window.__a32x.instrumentTag();
    if (!tag) throw new Error('no instrument registered by ' + page);
    const el = document.createElement(tag);
    el.setAttribute('url', location.origin + ROOT + page + '?Index=' + index);
    el.setAttribute('Index', index);
    document.getElementById('panel').appendChild(el);
    window.__a32x.started(el);
  } catch (e) {
    log('load failed: ' + (e && e.stack || e));
  }
})();
