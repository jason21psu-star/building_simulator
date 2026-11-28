// Equipment view: any air unit built from sections (docs/AHU_SECTIONS_DESIGN.md, section 8).
// The unit publishes its section list as the `layout` signal; this draws it: the supply path
// left to right, the return (or exhaust) path above it.  AHU-1 lands where it always was.
(function () {
  const tcol = t => { const x = Math.max(0, Math.min(1, (t - 40) / 60)); const l = (a, b) => Math.round(a + (b - a) * x);
    return `rgb(${l(60, 220)},${l(120, 60)},${l(220, 40)})`; };
  const f1 = v => (v == null ? '—' : Number(v).toFixed(1));
  const f0 = v => (v == null ? '—' : Math.round(Number(v)).toLocaleString());
  const f2 = v => (v == null ? '—' : Number(v).toFixed(2));
  const CONTACT = {frz_stat: 'Freezestat', hi_static: 'High static', ra_smoke: 'RA smoke', sa_smoke: 'SA smoke'};
  const RESET = {frz_reset: 'Reset freezestat', hs_reset: 'Reset high static'};
  const RESET_OF = {frz_stat: 'frz_reset', hi_static: 'hs_reset'};
  const WIDTH = {mixing_box: 185, damper: 100, ducted_inlet: 90, filter: 35, water_coil: 40, station: 65,
                 steam_humidifier: 50, fan: 55, duct: 75, energy_wheel: 70};

  function damper(x, y, vertical, id) {
    return vertical
      ? `<g id="${id}"><line x1="${x}" y1="${y - 22}" x2="${x}" y2="${y + 22}" stroke="var(--line)" stroke-width="2"/>
         <line class="blade" x1="${x - 12}" y1="${y}" x2="${x + 12}" y2="${y}" stroke="var(--ink)" stroke-width="3"/></g>`
      : `<g id="${id}"><line x1="${x - 22}" y1="${y}" x2="${x + 22}" y2="${y}" stroke="var(--line)" stroke-width="2"/>
         <line class="blade" x1="${x}" y1="${y - 12}" x2="${x}" y2="${y + 12}" stroke="var(--ink)" stroke-width="3"/></g>`;
  }
  function coil(x, label, id, y = 182) {
    return `<rect id="${id}" x="${x}" y="${y}" width="16" height="66" rx="2" fill="var(--chip)" stroke="var(--ink)"/>
      <text x="${x + 8}" y="${y - 6}" text-anchor="middle" class="al">${label}</text>`;
  }
  function fan(x, y, id, r = 15) {
    const k = r / 15;
    return `<g><circle cx="${x}" cy="${y}" r="${r}" fill="none" stroke="var(--line)" stroke-width="1.5"/>
      <g id="fan_${id}" class="ahufan"><path d="M${x},${y} l${-4 * k},${-12 * k} l${8 * k},0 z M${x},${y} l${12 * k},${-4 * k} l0,${8 * k} z M${x},${y} l${4 * k},${12 * k} l${-8 * k},0 z M${x},${y} l${-12 * k},${4 * k} l0,${-8 * k} z" fill="var(--muted)"/></g>
      <text x="${x + 20}" y="${y + 4}" class="al" id="fanlbl_${id}"></text></g>`;
  }
  const width = s => s.type === 'fan_array' ? 65 * Math.ceil(s.fans.length / 2) - 5 : (WIDTH[s.type] || 50);

  // ---------------------------------------------------------------- drawing (once per layout)
  // another unit's name in the drawing, as a link to its page (docs/NAVIGATION_DESIGN.md section 3.2)
  const svgLink = (name, textEl) => name ? `<a href="#${encodeURIComponent(name)}">${textEl}</a>` : textEl;

  function draw(L, links = {}) {
    let x = 20, parts = [];
    const pos = [];
    L.supply.forEach((s, i) => { pos.push(x); x += width(s); });
    const end = x, W = L.mixing ? Math.max(760, end + 20) : Math.max(760, end + 75);   // room for 'from AHU-1'
    const ret = L.return || [], rf = ret.find(r => r.type === 'fan'), rr = ret.find(r => r.type === 'return');
    // return path above the supply (mixing box units)
    if (L.mixing) {
      parts.push(`<rect x="70" y="40" width="${W - 100}" height="50" fill="none" stroke="var(--ink)" stroke-width="1.5"/>
        <text x="${W - 25}" y="70" class="al">RA</text><text x="40" y="70" class="al">EA</text>`);
      if (rf) parts.push(`<g><circle cx="300" cy="65" r="17" fill="none" stroke="var(--line)" stroke-width="1.5"/>
         <g id="fan_${rf.tag}" class="ahufan"><path d="M300,65 l-4,-13 l8,0 z M300,65 l13,-4 l0,8 z M300,65 l4,13 l-8,0 z M300,65 l-13,4 l0,-8 z" fill="var(--muted)"/></g></g>
        <text x="300" y="34" text-anchor="middle" class="al">${rf.label}</text><text x="325" y="62" class="av" id="t_rf"></text>`);
      if (rr) parts.push(`<text x="${W - 240}" y="58" class="al">RAT / RH / CO2</text><text x="${W - 240}" y="74" class="av" id="t_ra"></text>`);
    } else if (ret.length) {
      // exhaust path (100 % OA units): from the space on the right, out through the EA damper on the left
      const wi = L.supply.findIndex(s => s.type === 'energy_wheel'), wx = wi >= 0 ? pos[wi] : 300;
      parts.push(`<rect x="20" y="40" width="${end - 20}" height="50" fill="none" stroke="var(--ink)" stroke-width="1.5"/>
        <text x="0" y="70" class="al">EA</text>${svgLink(links.exhaust_from,
          `<text x="${end + 5}" y="70" class="al">from ${links.exhaust_from || 'space'}</text>`)}`);
      ret.forEach(r => {
        if (r.type === 'damper') parts.push(`${damper(45, 65, false, 'd_' + r.tag)}<text x="45" y="34" text-anchor="middle" class="al">${r.label}</text>
          <text x="45" y="108" text-anchor="middle" class="av" id="t_${r.tag}"></text>`);
        if (r.type === 'fan') parts.push(`${fan(wx - 50, 65, r.tag, 17)}<text x="${wx - 50}" y="34" text-anchor="middle" class="al">${r.label}</text>`);
        if (r.type === 'filter') parts.push(`<rect x="${wx + 60}" y="40" width="10" height="50" fill="url(#pf)" stroke="var(--ink)"/>
          <text x="${wx + 65}" y="34" text-anchor="middle" class="al">${r.label}</text><text x="${wx + 65}" y="108" text-anchor="middle" class="av" id="t_x${r.tag}"></text>`);
        if (r.type === 'exhaust_air') parts.push(`<text x="${end - 190}" y="58" class="al">EAT / RH</text><text x="${end - 190}" y="74" class="av" id="t_eair"></text>`);
      });
    }
    parts.push(`<rect x="20" y="182" width="${end - 20}" height="66" fill="none" stroke="var(--ink)" stroke-width="1.5"/>
      <text x="0" y="220" class="al">OA</text><text x="${end + 5}" y="220" class="al">SA</text>` +
      (links.supply_to ? svgLink(links.supply_to, `<text x="${end + 5}" y="234" class="al">to ${links.supply_to}</text>`) : ''));
    L.supply.forEach((s, i) => {
      const p = pos[i], id = `s${i}`;
      if (s.type === 'mixing_box') {
        parts.push(`${damper(p + 75, 65, false, 'd_ea')}
          <text x="${p + 75}" y="34" text-anchor="middle" class="al">EA</text><text x="${p + 75}" y="108" text-anchor="middle" class="av" id="t_ea"></text>
          <rect x="${p + 120}" y="90" width="40" height="92" fill="none" stroke="var(--ink)" stroke-width="1.5"/>
          ${damper(p + 140, 136, true, 'd_ra')}
          <text x="${p + 168}" y="140" class="al">RA</text><text x="${p + 168}" y="154" class="av" id="t_radmpr"></text>
          ${damper(p + 40, 215, false, 'd_oa')}
          <text x="${p + 40}" y="270" text-anchor="middle" class="av" id="t_oa"></text>`);
      } else if (s.type === 'ducted_inlet') {
        parts.push(`${damper(p + 45, 215, true, 'd_' + s.tag)}${svgLink(links.inlet_from,
          `<text x="${p + 45}" y="176" text-anchor="middle" class="al">${links.inlet_from || s.label} air</text>`)}
          <text x="${p + 45}" y="270" text-anchor="middle" class="av" id="t_${s.tag}"></text>
          <text x="${p + 45}" y="284" text-anchor="middle" class="al" id="t_${s.tag}_t"></text>`);
      } else if (s.type === 'damper') {
        parts.push(`${damper(p + 30, 215, false, 'd_' + s.tag)}<text x="${p + 30}" y="176" text-anchor="middle" class="al">${s.label}</text>
          <text x="${p + 30}" y="270" text-anchor="middle" class="av" id="t_${s.tag}"></text>`);
      } else if (s.type === 'energy_wheel') {
        parts.push(`<rect x="${p + 5}" y="${L.mixing ? 182 : 40}" width="30" height="${L.mixing ? 66 : 208}" rx="10" fill="var(--chip)" stroke="var(--ink)" id="w_${id}"/>
          <text x="${p + 42}" y="${L.mixing ? 176 : 128}" class="al">${s.label}</text>
          <text x="${p + 42}" y="143" class="av" id="t_${id}_rpm"></text>
          <text x="${p + 20}" y="270" text-anchor="middle" class="av" id="t_${id}"></text>
          <text x="${p + 42}" y="158" class="al" id="t_${id}_ex"></text>`);
      } else if (s.type === 'filter') {
        parts.push(`<rect x="${p}" y="182" width="10" height="66" fill="url(#pf)" stroke="var(--ink)"/><text x="${p + 5}" y="176" text-anchor="middle" class="al">${s.label}</text>
          <text x="${p + 5}" y="270" text-anchor="middle" class="av" id="t_${id}"></text>`);
      } else if (s.type === 'water_coil') {
        parts.push(`${coil(p, s.label, 'c_' + id)}<text x="${p + 8}" y="270" text-anchor="middle" class="av" id="t_${id}"></text>`);
      } else if (s.type === 'station') {
        const c = p + 10, temps = s.sensors.filter(x => x.kind === 'temp' || x.kind === 'averaging');
        const rh = s.sensors.find(x => x.kind === 'rh'), fz = s.sensors.find(x => x.kind === 'freezestat');
        parts.push(`<text x="${c}" y="176" text-anchor="middle" class="al">${s.label}</text>
          <text x="${c}" y="${rh ? 210 : 200}" text-anchor="middle" class="av" id="t_${id}_t"></text>`);
        if (rh) parts.push(`<text x="${c}" y="226" text-anchor="middle" class="av" id="t_${id}_rh"></text>`);
        if (fz) parts.push(`<text x="${c}" y="230" text-anchor="middle" class="al">FZ</text><text x="${c}" y="244" text-anchor="middle" class="av" id="t_${id}_fz"></text>`);
        s._temp = temps.length ? temps[0].name : null; s._rh = rh ? rh.name : null; s._fz = !!fz;
      } else if (s.type === 'fan_array') {
        s.fans.forEach((d, k) => parts.push(fan(p + 65 * Math.floor(k / 2), k % 2 ? 235 : 195, d)));
      } else if (s.type === 'fan') {
        parts.push(`${fan(p + 20, 215, s.tag, 17)}<text x="${p + 20}" y="176" text-anchor="middle" class="al">${s.label}</text>
          <text x="${p + 20}" y="270" text-anchor="middle" class="av" id="t_${id}_hz"></text>`);
        s._hz = `t_${id}_hz`;
      } else if (s.type === 'steam_humidifier') {
        parts.push(`<line x1="${p + 5}" y1="186" x2="${p + 5}" y2="244" stroke="var(--accent)" stroke-width="2" stroke-dasharray="3 3" id="hum_${id}"/>
          <text x="${p + 5}" y="176" text-anchor="middle" class="al">${s.label}</text><text x="${p + 5}" y="270" text-anchor="middle" class="av" id="t_${id}"></text>`);
      } else if (s.type === 'duct') {
        parts.push(`<text x="${p + 25}" y="176" text-anchor="middle" class="al">duct static</text><text x="${p + 25}" y="210" text-anchor="middle" class="av" id="t_${id}_sp"></text>
          <text x="${p + 25}" y="226" text-anchor="middle" class="al" id="t_${id}_dis"></text>`);
      } else if (VIEWS._airSection && VIEWS._airSection[s.type]) {
        parts.push(VIEWS._airSection[s.type].draw(s, p, id, L));
      }
    });
    const hasInlet = L.supply.some(s => s.type === 'ducted_inlet');
    parts.push(`<text x="20" y="${hasInlet ? 302 : 295}" class="al" id="t_summary"></text>
      <defs><pattern id="pf" width="4" height="4" patternUnits="userSpaceOnUse"><path d="M0,4 l4,-4" stroke="var(--muted)"/></pattern></defs>`);
    return `<svg class="ahusvg" viewBox="0 0 ${W} ${hasInlet ? 308 : 300}" role="img" aria-label="Air unit schematic">${parts.join('')}</svg>`;
  }

  const view = {
    html: `
    <style>
      .ahusvg text.al { font: 10px system-ui, sans-serif; fill: var(--muted); }
      .ahusvg text.av { font: 600 11px system-ui, sans-serif; fill: var(--ink); }
      .ahufan { transform-box: fill-box; transform-origin: center; animation: spin .6s linear infinite; animation-play-state: paused; }
      .safety { display:flex; flex-wrap:wrap; gap:8px; margin: 8px 0; }
      .safety .pill { font-size: 13px; padding: 3px 10px; }
      .drv td, .drv th { padding: 4px 5px; font-size: 13px; }
      .drv button { padding: 2px 7px; font-size: 12px; }
      .drv button.sel { background: var(--accent); color: #fff; border-color: var(--accent); }
    </style>
    <div id="au_svg"></div>
    <div class="safety" id="ahu_safety"></div>
    <table class="drv" style="margin-top:6px">
      <thead><tr><th>Drive</th><th>Keypad</th><th>Status</th><th class="v">Hz</th><th class="v">A</th><th>Hand ref</th><th>Warnings</th></tr></thead>
      <tbody id="ahu_drives"></tbody>
    </table>
    <table style="margin-top:10px"><tbody id="ahu_vals"></tbody></table>`,

    render(s) {
      const g = s.signals, $ = id => document.getElementById(id);
      if (!g.layout) return;
      const box = $('au_svg');
      const me = ((s.host || {}).units || []).find(x => x.name === s.unit.name) || {};
      const key = g.layout + JSON.stringify(me.links || {});
      if (box.dataset.layout !== key) {
        view.L = JSON.parse(g.layout);
        box.innerHTML = draw(view.L, me.links || {});
        box.dataset.layout = key;
      }
      const L = view.L;
      const set = (id, txt) => { const e = $(id); if (e) e.textContent = txt; };
      const turn = (id, open, vertical) => { const b = document.querySelector('#' + id + ' .blade');
        if (b) b.setAttribute('transform', `rotate(${(1 - open / 100) * 90 * (vertical ? -1 : 1)} ${b.getAttribute('x1') * 0.5 + b.getAttribute('x2') * 0.5} ${b.getAttribute('y1') * 0.5 + b.getAttribute('y2') * 0.5})`); };
      const spin = (id, hz) => { const el = $('fan_' + id); if (!el) return;
        el.style.animationPlayState = hz > 1 ? 'running' : 'paused';
        if (hz > 1) el.style.animationDuration = (20 / hz).toFixed(2) + 's'; };
      const vals = [];
      L.supply.forEach((sec, i) => {
        const id = `s${i}`;
        if (sec.type === 'mixing_box') {
          turn('d_oa', g.oa_dmpr_pos); turn('d_ra', g.ra_dmpr_pos, true); turn('d_ea', g.ea_dmpr_pos);
          set('t_oa', `${f0(g.oa_dmpr_pos)}% · ${f0(g.oa_cfm)} cfm`);
          set('t_ea', `${f0(g.ea_dmpr_pos)}%`);
          set('t_radmpr', `${f0(g.ra_dmpr_pos)}%`);
          vals.push(['True mixed air', f1(g.mixed_temp) + ' °F']);
        } else if (sec.type === 'ducted_inlet') {
          turn('d_' + sec.tag, g[sec.pos], true);
          set('t_' + sec.tag, `${f0(g[sec.pos])}%` + (g[sec.es] ? ' ✓' : ' ·'));
          set(`t_${sec.tag}_t`, `${f0(g[sec.cfm])} cfm · ${f1(g[sec.temp])}°F`);
          vals.push([`Air from ${sec.label}`, `${f0(g[sec.cfm])} cfm at ${f1(g[sec.temp])} °F`]);
        } else if (sec.type === 'damper') {
          turn('d_' + sec.tag, g[sec.pos]);
          set('t_' + sec.tag, `${f0(g[sec.pos])}%` + (sec.es ? (g[sec.es] ? ' ✓' : ' ·') : ''));
        } else if (sec.type === 'energy_wheel') {
          set(`t_${id}_rpm`, `${f1(g[sec.rpm])} rpm`);
          set('t_' + id, `${f0(g[sec.eff_s])}% eff`);
          set(`t_${id}_ex`, `exhaust leaving ${f1(g[sec.ex_lat])}°F`);
          const w = $('w_' + id); if (w) w.setAttribute('fill', g[sec.frost] > 20 ? '#cfe3f5' : 'var(--chip)');
          vals.push(['Wheel effectiveness sensible / latent', `${f1(g[sec.eff_s])} / ${f1(g[sec.eff_l])} % · ${f1(g[sec.rpm])} rpm` + (g[sec.rot] ? '' : ' · NOT TURNING')]);
          vals.push(['Wheel frost · exhaust-side dP', `${f0(g[sec.frost])} % · ${f2(g[sec.dp])}"`]);
          vals.push(['Exhaust leaving wheel', f1(g[sec.ex_lat]) + ' °F']);
        } else if (sec.type === 'filter') {
          set('t_' + id, `${f2(g[sec.dp])}"`);
        } else if (sec.type === 'water_coil') {
          const c = $('c_' + id); if (c) c.setAttribute('fill', g[sec.frozen] ? 'var(--bad)' : tcol(g[sec.lwt]));
          set('t_' + id, `${f0(g[sec.pos])}%`);
          vals.push([`${sec.name} leaving air / water`, `${f1(g[sec.lat])} / ${f1(g[sec.lwt])} °F · ${f1(g[sec.gpm])} gpm · ${f1(g[sec.load])} ${sec.load_units}`]);
        } else if (sec.type === 'station') {
          if (sec._temp) set(`t_${id}_t`, `${f1(g[sec._temp])}°F`);
          if (sec._rh) set(`t_${id}_rh`, `${f0(g[sec._rh])}% RH`);
          if (sec._fz) set(`t_${id}_fz`, g.frz_tripped ? 'TRIPPED' : `${f1(g.coldest_temp)}°F`);
        } else if (sec.type === 'fan_array') {
          sec.fans.forEach(d => { spin(d, g[d + '_freq']); set('fanlbl_' + d, `${f0(g[d + '_cfm'])}`); });
          vals.push(['Fan leaving (fan heat)', f1(g.fan_lat) + ' °F']);
          vals.push([`Barometric dampers ${sec.fans.map(d => sec.labels[d]).join(', ')}`, sec.fans.map(d => f0(g[d + '_bd_pos']) + '%').join(' / ')]);
        } else if (sec.type === 'fan') {
          spin(sec.tag, g[sec.tag + '_freq']); set(sec._hz, `${f1(g[sec.tag + '_freq'])} Hz`);
          vals.push(['Fan leaving (fan heat)', f1(g.fan_lat) + ' °F']);
        } else if (sec.type === 'steam_humidifier') {
          set('t_' + id, g.hum_hl_tripped ? 'HL TRIP' : `${f0(g[sec.pos])}%`);
          const grid = $('hum_' + id); if (grid) grid.style.opacity = g.steam_lb_h > 0 ? 1 : 0.2;
          vals.push(['Steam', f1(g.steam_lb_h) + ' lb/h']);
        } else if (sec.type === 'duct') {
          set(`t_${id}_sp`, `${f2(g[sec.static])}" w.c.`);
          set(`t_${id}_dis`, g.discharge_static != null ? `discharge ${f2(g.discharge_static)}"` : (g.oa_flow != null ? `${f0(g.oa_flow)} cfm` : ''));
          vals.push(['Fan total pressure', f2(g.fan_dp) + '" w.c.']);
          if (g.vav_open_pct != null) vals.push(['VAV boxes open (aggregate)' + ((me.children || []).length
            ? ' · ' + me.children.map(n => `<a class="ulink" href="#${encodeURIComponent(n)}">${n}</a>`).join(' ') : ''),
            f0(g.vav_open_pct) + ' %']);
        } else if (VIEWS._airSection && VIEWS._airSection[sec.type]) {
          VIEWS._airSection[sec.type].render(sec, id, g, set, turn, spin, vals);
        }
      });
      (L.return || []).forEach(r => {
        if (r.type === 'fan') { spin(r.tag, g[r.tag + '_freq']); if (L.mixing) set('t_rf', `${f1(g[r.tag + '_freq'])} Hz · ${f0(g.return_cfm)} cfm`); }
        if (r.type === 'return') set('t_ra', `${f1(g[r.temp])}°F ${f0(g[r.rh])}% ${f0(g[r.co2])} ppm`);
        if (r.type === 'damper') { turn('d_' + r.tag, g[r.pos]); set('t_' + r.tag, `${f0(g[r.pos])}%` + (r.es ? (g[r.es] ? ' ✓' : ' ·') : '')); }
        if (r.type === 'filter') set('t_x' + r.tag, `${f2(g[r.dp])}"`);
        if (r.type === 'exhaust_air') set('t_eair', `${f1(g[r.temp])}°F ${f0(g[r.rh])}% · ${f0(g.ea_cfm)} cfm`);

        if (VIEWS._airSection && VIEWS._airSection[r.type] && VIEWS._airSection[r.type].renderReturn)
          VIEWS._airSection[r.type].renderReturn(r, g, set, spin, vals);
      });
      vals.push(['Supply dew point', f1(g.sa_dewpoint) + ' °F']);
      if (L.mixing) vals.push(['Mixing / return plenum', Number(g.mix_plenum_p).toFixed(3) + ' / ' + Number(g.return_plenum_p).toFixed(3) + '"']);
      set('t_summary', `${g.sim_clock} · ${g.occupied ? 'occupied' : 'unoccupied'} · supply ${f0(g.supply_cfm)} cfm` +
        (g.vav_demand_cfm != null ? ` (VAV demand ${f0(g.vav_demand_cfm)}${g.starved ? ', STARVED' : ''})` : '') +
        (g.oa_fraction != null ? ` · OA ${f1(g.oa_fraction)}%` : '') +
        (g.building_p != null ? ` · bldg ${Number(g.building_p).toFixed(3)}"` : '') +
        (g.zone_temp != null ? ` · zone ${f1(g.zone_temp)}°F` : '') + ` · OAT ${f1(g.oat)}°F`);

      // safeties: the chain into the drives, with the manual resets next to their device
      const pill = (ok, txt) => `<span class="pill ${ok ? 'on' : 'err'}">${txt}</span>`;
      let html = '';
      for (const n of L.safety_chain) {
        html += pill(g[n], CONTACT[n] || n);
        const r = RESET_OF[n];
        if (r && L.resets.includes(r)) html += ` <button onclick="keypad('${r}')">${RESET[r]}</button>`;
      }
      html += pill(g.safety_chain_ok, g.safety_chain_ok ? 'Safety chain closed' : 'Safety chain OPEN: drives coast');
      const frozen = L.supply.filter(x => x.type === 'water_coil').some(x => g[x.frozen]);
      if (frozen) html += pill(false, 'COIL FROZEN') + ` <button onclick="keypad('coil_repair')">Repair coils</button>`;
      if (g.hum_hl_tripped) html += pill(false, 'Hum high limit');
      if (g.duct_wetting) html += pill(false, 'Wet duct');
      if (VIEWS._airSection) for (const k in VIEWS._airSection) if (VIEWS._airSection[k].pills) html += VIEWS._airSection[k].pills(g, L, pill);
      $('ahu_safety').innerHTML = html;

      const rows = (g.drives || '').split('\n').filter(Boolean).map(line => {
        const [d, mode, status, hz, amps, warn, href] = line.split('|');
        const btn = k => `<button class="${mode === k ? 'sel' : ''}" onclick="keypad('${d}.${k}')">${k[0].toUpperCase() + k.slice(1)}</button>`;
        return `<tr><td><b>${L.drives[d] || d}</b></td><td>${btn('off')} ${btn('hand')} ${btn('auto')} <button onclick="keypad('${d}.reset')">Reset</button></td>
          <td>${status}</td><td class="v">${hz}</td><td class="v">${amps}</td>
          <td><input type="number" value="${href}" style="width:56px" onchange="keypad('${d}.hand_ref', parseFloat(this.value))"></td>
          <td class="muted">${warn}</td></tr>`;
      });
      const tb = $('ahu_drives');
      if (!tb.contains(document.activeElement)) tb.innerHTML = rows.join('');
      $('ahu_vals').innerHTML = vals.map(([k, v]) => `<tr><td>${k}</td><td class="v">${v}</td></tr>`).join('');
    },
  };
  for (const t of ['ahu_vav_econ', 'ahu', 'doas']) VIEWS[t] = view;
})();
