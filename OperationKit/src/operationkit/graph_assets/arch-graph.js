/* Offline topology viewer. All domain vocabulary comes from the payload. */
(function () {
  'use strict';
  var doc = document;
  var NS = 'http://www.w3.org/2000/svg';
  var NODE_W = 204, NODE_H = 76, LANE_W = 260, GAP_Y = 28, TOP = 80;
  var instance = 0;

  function el(tag, cls, text) {
    var node = doc.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }
  function svgEl(tag, attrs, text) {
    var node = doc.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, String(attrs[key])); });
    if (text != null) node.textContent = String(text);
    return node;
  }
  function norm(text) {
    text = String(text == null ? '' : text);
    return (text.normalize ? text.normalize('NFC') : text).toLowerCase();
  }
  function compare(a, b) { return a < b ? -1 : a > b ? 1 : 0; }
  function byId(a, b) { return compare(a.id, b.id); }
  function typing(target) {
    return target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
  }
  function short(text, limit) {
    var chars = Array.from(String(text || '')), width = 0, result = '';
    for (var i = 0; i < chars.length; i++) {
      width += chars[i].codePointAt(0) > 255 ? 1.8 : 1;
      if (width > limit - 1) return result + '…';
      result += chars[i];
    }
    return result;
  }
  function indexById(items) {
    var result = new Map();
    items.forEach(function (item) { result.set(item.id, item); });
    return result;
  }

  /* Pure O(V log V + E log E) layered layout. No DOM reads, stored coordinates or
     iterative force simulation. Two stable barycentre sweeps order each lane. */
  function layout(graph) {
    var lanes = graph.lanes.slice().sort(function (a, b) { return a.order - b.order || byId(a, b); });
    var groups = new Map(), adjacent = new Map(), rank = new Map(), positions = new Map();
    lanes.forEach(function (lane) { groups.set(lane.id, []); });
    graph.nodes.slice().sort(byId).forEach(function (node) {
      groups.get(node.lane).push(node);
      adjacent.set(node.id, []);
    });
    /* Stable accumulation order prevents floating barycentre ties from varying
       when callers reorder otherwise identical edge arrays. */
    graph.edges.slice().sort(byId).forEach(function (edge) {
      adjacent.get(edge.source).push(edge.target);
      adjacent.get(edge.target).push(edge.source);
    });
    function rankAll() {
      groups.forEach(function (nodes) {
        nodes.forEach(function (node, i) { rank.set(node.id, i / Math.max(1, nodes.length - 1)); });
      });
    }
    rankAll();
    [lanes, lanes.slice().reverse()].forEach(function (sweep) {
      sweep.forEach(function (lane) {
        var nodes = groups.get(lane.id), barycentres = new Map();
        nodes.forEach(function (node) {
          var neighbors = adjacent.get(node.id), sum = 0;
          neighbors.forEach(function (id) { sum += rank.get(id); });
          barycentres.set(node.id, neighbors.length ? sum / neighbors.length : rank.get(node.id));
        });
        nodes.sort(function (a, b) { return barycentres.get(a.id) - barycentres.get(b.id) || byId(a, b); });
        nodes.forEach(function (node, i) { rank.set(node.id, i / Math.max(1, nodes.length - 1)); });
      });
    });
    var height = 180;
    lanes.forEach(function (lane, column) {
      var nodes = groups.get(lane.id);
      height = Math.max(height, TOP + nodes.length * (NODE_H + GAP_Y) + 24);
      nodes.forEach(function (node, row) {
        positions.set(node.id, { x: column * LANE_W + 24, y: TOP + row * (NODE_H + GAP_Y), column: column });
      });
    });
    return { lanes: lanes, positions: positions, width: Math.max(280, lanes.length * LANE_W), height: height };
  }

  function init(host) {
    var key = host.getAttribute('data-graph-key');
    var graph = key && window.OPERATION_ARCH_GRAPHS ? window.OPERATION_ARCH_GRAPHS[key] : window.AGENTFABRIC_ARCH_GRAPH;
    var fallback = host.querySelector('.arch-graph-fallback');
    if (!graph || !fallback || !Array.isArray(graph.nodes) || !Array.isArray(graph.edges)) return;
    var geometry;
    var started = window.performance ? window.performance.now() : 0;
    try { geometry = layout(graph); } catch (ignored) { return; }
    if (window.performance) host.dataset.layoutMs = (window.performance.now() - started).toFixed(3);
    instance++;
    var prefix = 'ag-view-' + instance;
    var nodes = indexById(graph.nodes), kinds = indexById(graph.node_kinds), edgeKinds = indexById(graph.edge_kinds);
    var nodeElements = new Map(), edgeElements = new Map(), edgeRows = indexById(graph.edges);
    var activeLanes = new Set(graph.lanes.map(function (lane) { return lane.id; }));
    var activeEdges = new Set(graph.edge_kinds.map(function (kind) { return kind.id; }));
    var selected = null, hits = [], hitIndex = -1, tableMode = false, drag = null;
    var view = { x: 0, y: 0, w: geometry.width, h: geometry.height }, fittedWidth = geometry.width;
    var incoming = new Map(), outgoing = new Map();
    graph.nodes.forEach(function (node) { incoming.set(node.id, []); outgoing.set(node.id, []); });
    graph.edges.forEach(function (edge) { outgoing.get(edge.source).push(edge); incoming.get(edge.target).push(edge); });
    incoming.forEach(function (edges) { edges.sort(byId); });
    outgoing.forEach(function (edges) { edges.sort(byId); });

    var enhanced = el('div', 'arch-graph-enhanced');
    var heading = el('div', 'arch-graph-heading');
    heading.appendChild(el('strong', '', graph.title));
    var tableButton = button('표로 보기', function () { toggleTable(!tableMode); });
    tableButton.setAttribute('aria-expanded', 'false');
    heading.appendChild(tableButton);
    enhanced.appendChild(heading);
    if (graph.subtitle) enhanced.appendChild(el('p', 'arch-graph-subtitle', graph.subtitle));
    var controls = el('div', 'arch-graph-controls');
    var toolbar = el('div', 'arch-graph-toolbar');
    var searchLabel = el('label', 'arch-graph-search', '검색 ');
    var search = el('input');
    search.type = 'search'; search.placeholder = '노드 검색 (/)'; search.autocomplete = 'off';
    search.setAttribute('aria-label', '노드 검색');
    searchLabel.appendChild(search); toolbar.appendChild(searchLabel);
    toolbar.appendChild(button('다음 결과', nextHit));
    var modeLabel = el('label', '', '영향 범위 '), mode = el('select');
    mode.setAttribute('aria-label', '영향 범위');
    [['one', '연결 강조 (1-hop)'], ['two', '확장 (2-hop)'],
      ['up', '상위 의존 (Upstream)'], ['down', '하위 영향 (Downstream)']].forEach(function (item) {
      var option = el('option', '', item[1]); option.value = item[0]; mode.appendChild(option);
    });
    modeLabel.appendChild(mode); toolbar.appendChild(modeLabel);
    toolbar.appendChild(button('+', function () { zoom(0.8); }, '확대'));
    toolbar.appendChild(button('−', function () { zoom(1.25); }, '축소'));
    toolbar.appendChild(button('화면에 맞춤 (0)', fit));
    toolbar.appendChild(button('모두 보기', reset));
    controls.appendChild(toolbar);
    var filters = el('div', 'arch-graph-filters'), chips = [];
    function filterGroup(label, specs, active) {
      var field = el('fieldset'), legend = el('legend', '', label);
      field.appendChild(legend);
      specs.forEach(function (spec) {
        var chip = button(spec.label, function () {
          if (active.has(spec.id)) active.delete(spec.id); else active.add(spec.id);
          chip.setAttribute('aria-pressed', String(active.has(spec.id)));
          if (selected && !activeLanes.has(nodes.get(selected).lane)) clearSelection();
          if (active === activeLanes && search.value.trim()) runSearch(); else update();
        });
        chip.className = 'arch-graph-chip'; chip.setAttribute('aria-pressed', 'true');
        if (spec.style) chip.classList.add('arch-style-' + spec.style);
        chips.push({ button: chip, id: spec.id, active: active });
        field.appendChild(chip);
      });
      filters.appendChild(field);
    }
    filterGroup('영역', geometry.lanes, activeLanes);
    filterGroup('관계', graph.edge_kinds.slice().sort(byId), activeEdges);
    controls.appendChild(filters);
    var legend = el('ul', 'arch-graph-legend');
    graph.node_kinds.slice().sort(byId).forEach(function (kind) {
      legend.appendChild(el('li', 'arch-tone-' + kind.tone, kind.label));
    });
    controls.appendChild(legend);
    controls.appendChild(el('p', 'arch-graph-help', '배경을 끌어 이동 · Ctrl/⌘+휠로 확대 · Tab으로 노드 이동 · Enter/Space로 선택 · Esc로 해제'));
    enhanced.appendChild(controls);
    var status = el('p', 'arch-graph-status');
    status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite'); status.setAttribute('aria-atomic', 'true');
    enhanced.appendChild(status);
    var workspace = el('div', 'arch-graph-workspace'), canvas = el('div', 'arch-graph-canvas');
    var svg = svgEl('svg', { role: 'group', tabindex: '0', 'aria-label': graph.title + ' — 구조 지도', 'aria-describedby': prefix + '-help' });
    controls.querySelector('.arch-graph-help').id = prefix + '-help';
    var defs = svgEl('defs');
    var marker = svgEl('marker', { id: prefix + '-arrow', viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse' });
    marker.appendChild(svgEl('path', { d: 'M 0 0 L 10 5 L 0 10 z', class: 'arch-arrow' }));
    defs.appendChild(marker); svg.appendChild(defs);
    var laneLayer = svgEl('g', { 'aria-hidden': 'true' });
    geometry.lanes.forEach(function (lane, i) {
      var group = svgEl('g', { class: 'arch-lane', 'data-lane-id': lane.id });
      group.appendChild(svgEl('rect', { x: i * LANE_W + 4, y: 4, width: LANE_W - 8, height: geometry.height - 8, rx: 12 }));
      group.appendChild(svgEl('text', { x: i * LANE_W + 20, y: 30 }, short(lane.label, 26)));
      group.appendChild(svgEl('title', {}, lane.label)); laneLayer.appendChild(group);
    });
    svg.appendChild(laneLayer);
    var edgeLayer = svgEl('g', { class: 'arch-edges', 'aria-hidden': 'true' });
    graph.edges.forEach(function (edge, i) {
      var start = geometry.positions.get(edge.source), end = geometry.positions.get(edge.target);
      var path = svgEl('path', { d: edgePath(start, end, i), class: 'arch-edge arch-style-' + edgeKinds.get(edge.kind).style,
        'marker-end': 'url(#' + prefix + '-arrow)' });
      path.appendChild(svgEl('title', {}, edgeKinds.get(edge.kind).label + (edge.evidence ? ': ' + edge.evidence : '')));
      edgeLayer.appendChild(path); edgeElements.set(edge.id, path);
    });
    svg.appendChild(edgeLayer);
    var nodeLayer = svgEl('g', { class: 'arch-nodes' });
    graph.nodes.slice().sort(byId).forEach(function (node) {
      var pos = geometry.positions.get(node.id), kind = kinds.get(node.kind);
      var group = svgEl('g', { transform: 'translate(' + pos.x + ',' + pos.y + ')', tabindex: '0', role: 'button',
        class: 'arch-node arch-tone-' + kind.tone, 'data-node-id': node.id, 'aria-pressed': 'false',
        'aria-label': node.label + ' · ' + kind.label + ' · ' + node.status });
      group.appendChild(svgEl('rect', { width: NODE_W, height: NODE_H, rx: 8 }));
      group.appendChild(svgEl('text', { x: 12, y: 25, class: 'arch-node-label' }, short(node.label, 22)));
      group.appendChild(svgEl('text', { x: 12, y: 46, class: 'arch-node-subtitle' }, short(node.subtitle || kind.label, 27)));
      group.appendChild(svgEl('text', { x: 12, y: 64, class: 'arch-node-status' }, node.status));
      group.appendChild(svgEl('title', {}, node.label + '\n' + node.subtitle));
      group.addEventListener('click', function () { select(node.id, false, false); });
      group.addEventListener('focus', function () { center(node.id); });
      group.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault(); event.stopPropagation(); select(node.id, false, false);
        }
      });
      nodeLayer.appendChild(group); nodeElements.set(node.id, group);
    });
    svg.appendChild(nodeLayer); canvas.appendChild(svg); workspace.appendChild(canvas);
    var inspector = el('section', 'arch-graph-inspector');
    inspector.setAttribute('role', 'region'); inspector.setAttribute('aria-label', '선택한 노드 정보');
    workspace.appendChild(inspector); enhanced.appendChild(workspace);
    if (graph.notices.length) {
      var notices = el('details', 'arch-graph-notices'); notices.appendChild(el('summary', '', '구조 관찰 ' + graph.notices.length + '개'));
      var list = el('ul'); graph.notices.forEach(function (notice) { list.appendChild(el('li', '', notice)); });
      notices.appendChild(list); controls.appendChild(notices);
    }
    host.insertBefore(enhanced, fallback);
    fallback.id = prefix + '-table'; tableButton.setAttribute('aria-controls', fallback.id);
    fallback.hidden = true; host.classList.add('arch-graph-ready');
    search.addEventListener('input', function (event) { if (!event.isComposing) runSearch(); });
    search.addEventListener('compositionend', runSearch);
    search.addEventListener('keydown', function (event) {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Enter') { event.preventDefault(); nextHit(); }
    });
    mode.addEventListener('change', update);
    host.addEventListener('keydown', function (event) {
      if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); clearSelection(); }
      if (typing(event.target) || tableMode) return;
      if (event.key === '/') { event.preventDefault(); event.stopPropagation(); search.focus(); search.select(); }
      else if (event.key === '+' || event.key === '=') { event.preventDefault(); zoom(0.8); }
      else if (event.key === '-') { event.preventDefault(); zoom(1.25); }
      else if (event.key === '0') { event.preventDefault(); fit(); }
    });
    svg.addEventListener('wheel', function (event) {
      if (!(event.ctrlKey || event.metaKey || event.altKey)) return;
      event.preventDefault(); var bounds = svg.getBoundingClientRect();
      zoom(event.deltaY < 0 ? 0.8 : 1.25, view.x + (event.clientX - bounds.left) * view.w / bounds.width,
        view.y + (event.clientY - bounds.top) * view.h / bounds.height);
    }, { passive: false });
    svg.addEventListener('pointerdown', function (event) {
      if (event.button !== 0 || event.target.closest('[data-node-id]')) return;
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
      svg.setPointerCapture(event.pointerId); canvas.classList.add('is-dragging');
    });
    svg.addEventListener('pointermove', function (event) {
      if (!drag || event.pointerId !== drag.id) return;
      var bounds = svg.getBoundingClientRect();
      view.x = drag.vx - (event.clientX - drag.x) * view.w / bounds.width;
      view.y = drag.vy - (event.clientY - drag.y) * view.h / bounds.height;
      applyView();
    });
    function endDrag(event) {
      if (drag && event.pointerId === drag.id) { drag = null; canvas.classList.remove('is-dragging'); }
    }
    svg.addEventListener('pointerup', endDrag); svg.addEventListener('pointercancel', endDrag);
    svg.addEventListener('lostpointercapture', endDrag);
    if (window.ResizeObserver) new window.ResizeObserver(function () { if (!tableMode) fit(); }).observe(canvas);
    else window.addEventListener('resize', function () { if (!tableMode) fit(); });
    window.addEventListener('hashchange', revealFallbackHash);
    clearSelection(); fit(); revealFallbackHash();

    function button(text, action, label) {
      var result = el('button', '', text); result.type = 'button';
      if (label) result.setAttribute('aria-label', label);
      result.addEventListener('click', action); return result;
    }
    function edgePath(a, b, ordinal) {
      var sy = a.y + NODE_H / 2, ty = b.y + NODE_H / 2, sx, tx, bend;
      if (a.column < b.column) {
        sx = a.x + NODE_W; tx = b.x; bend = Math.max(32, (tx - sx) / 2);
        return 'M' + sx + ',' + sy + ' C' + (sx + bend) + ',' + sy + ' ' + (tx - bend) + ',' + ty + ' ' + tx + ',' + ty;
      }
      if (a.column === b.column) {
        sx = a.x + NODE_W; tx = b.x + NODE_W; bend = sx + 16 + ordinal % 3 * 6;
        if (a === b) return 'M' + sx + ',' + (sy - 8) + ' C' + (bend + 16) + ',' + (sy - 36) + ' ' + (bend + 16) + ',' + (sy + 36) + ' ' + tx + ',' + (ty + 8);
        return 'M' + sx + ',' + sy + ' C' + bend + ',' + sy + ' ' + bend + ',' + ty + ' ' + tx + ',' + ty;
      }
      sx = a.x; tx = b.x + NODE_W; var route = 50 - ordinal % 4 * 4;
      return 'M' + sx + ',' + sy + ' C' + (sx - 18) + ',' + sy + ' ' + (sx - 18) + ',' + route + ' ' + (sx - 18) + ',' + route +
        ' L' + (tx + 18) + ',' + route + ' C' + (tx + 18) + ',' + route + ' ' + (tx + 18) + ',' + ty + ' ' + tx + ',' + ty;
    }
    function applyView() { svg.setAttribute('viewBox', [view.x, view.y, view.w, view.h].join(' ')); }
    function fit() {
      var visible = graph.nodes.filter(function (node) { return activeLanes.has(node.lane); });
      var left = 0, right = geometry.width, bottom = 180;
      if (visible.length) {
        left = Infinity; right = 0;
        visible.forEach(function (node) {
          var point = geometry.positions.get(node.id);
          left = Math.min(left, point.column * LANE_W); right = Math.max(right, (point.column + 1) * LANE_W);
          bottom = Math.max(bottom, point.y + NODE_H + 24);
        });
      }
      var aspect = Math.max(1, canvas.clientWidth) / Math.max(1, canvas.clientHeight);
      view.w = Math.max(right - left + 24, (bottom + 24) * aspect);
      fittedWidth = view.w;
      view.h = view.w / aspect; view.x = left - (view.w - (right - left)) / 2; view.y = -12;
      applyView();
    }
    function zoom(factor, x, y) {
      var limit = Math.max(fittedWidth, geometry.width, 500) * 8;
      var nextWidth = factor >= 1 ? Math.max(view.w, Math.min(limit, view.w * factor)) :
        Math.min(view.w, Math.max(120, view.w * factor));
      factor = nextWidth / view.w;
      x = x == null ? view.x + view.w / 2 : x; y = y == null ? view.y + view.h / 2 : y;
      view.x = x - (x - view.x) * factor; view.y = y - (y - view.y) * factor;
      view.w *= factor; view.h *= factor; applyView();
    }
    function center(id) {
      var point = geometry.positions.get(id); if (!point) return;
      view.x = point.x + NODE_W / 2 - view.w / 2; view.y = point.y + NODE_H / 2 - view.h / 2; applyView();
    }
    function toggleTable(show) {
      tableMode = show; controls.hidden = show; workspace.hidden = show; fallback.hidden = !show;
      if (show) fallback.open = true; else fit();
      tableButton.textContent = show ? '지도로 보기' : '표로 보기';
      tableButton.setAttribute('aria-expanded', String(show));
      status.textContent = show ? '전체 관계 표를 표시합니다.' : '구조 지도를 표시합니다.';
    }
    function revealFallbackHash() {
      var id;
      try { id = decodeURIComponent(window.location.hash.slice(1)); } catch (ignored) { return; }
      var target = id ? doc.getElementById(id) : null;
      if (!target || (target !== fallback && !fallback.contains(target))) return;
      toggleTable(true);
      for (var parent = target.parentElement; parent && parent !== host; parent = parent.parentElement) {
        if (parent.tagName === 'DETAILS') parent.open = true;
      }
      if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
      if (target.focus) target.focus({ preventScroll: true });
      if (target.scrollIntoView) target.scrollIntoView({ block: 'center' });
    }
    function reachable() {
      if (!selected) return null;
      var distance = new Map([[selected, 0]]), queue = [selected], cursor = 0;
      var limit = mode.value === 'one' ? 1 : mode.value === 'two' ? 2 : graph.nodes.length;
      while (cursor < queue.length) {
        var current = queue[cursor++], depth = distance.get(current);
        if (depth >= limit) continue;
        var edges = mode.value === 'up' ? outgoing.get(current) : mode.value === 'down' ? incoming.get(current) : outgoing.get(current).concat(incoming.get(current));
        edges.forEach(function (edge) {
          if (!activeEdges.has(edge.kind)) return;
          var target = edge.source === current ? edge.target : edge.source;
          if (!activeLanes.has(nodes.get(target).lane) || distance.has(target)) return;
          distance.set(target, depth + 1); queue.push(target);
        });
      }
      return distance;
    }
    function update() {
      var connected = reachable(), matches = new Set(hits);
      nodeElements.forEach(function (group, id) {
        var node = nodes.get(id), visible = activeLanes.has(node.lane);
        group.style.display = visible ? '' : 'none';
        group.setAttribute('tabindex', visible ? '0' : '-1'); group.setAttribute('aria-hidden', String(!visible));
        group.classList.toggle('is-selected', selected === id); group.setAttribute('aria-pressed', String(selected === id));
        group.classList.toggle('is-dimmed', !!connected && !connected.has(id) && !matches.has(id));
        group.classList.toggle('is-match', matches.has(id));
      });
      edgeElements.forEach(function (path, id) {
        var edge = edgeRows.get(id);
        path.style.display = activeEdges.has(edge.kind) && activeLanes.has(nodes.get(edge.source).lane) && activeLanes.has(nodes.get(edge.target).lane) ? '' : 'none';
        path.classList.toggle('is-dimmed', !!connected && !(connected.has(edge.source) && connected.has(edge.target)));
        path.classList.toggle('is-active', !!connected && connected.has(edge.source) && connected.has(edge.target));
      });
      Array.prototype.forEach.call(laneLayer.children, function (lane) {
        lane.style.display = activeLanes.has(lane.getAttribute('data-lane-id')) ? '' : 'none';
      });
    }
    function select(id, move, focus) {
      selected = id;
      if (move) center(id);
      renderInspector(nodes.get(id)); update();
      status.textContent = nodes.get(id).label + ' 선택. 들어오는 관계 ' + incoming.get(id).length + '개, 나가는 관계 ' + outgoing.get(id).length + '개.';
      if (focus) nodeElements.get(id).focus({ preventScroll: true });
    }
    function clearSelection() {
      selected = null; inspector.textContent = '';
      inspector.appendChild(el('p', '', graph.nodes.length ? '노드를 선택하면 설명과 근거를 볼 수 있습니다.' : '표시할 노드가 없습니다.'));
      update(); status.textContent = '노드 ' + graph.nodes.length + '개 · 관계 ' + graph.edges.length + '개';
    }
    function renderInspector(node) {
      inspector.textContent = '';
      inspector.appendChild(el('h3', '', node.label));
      inspector.appendChild(el('span', 'arch-status-badge', node.status));
      if (node.subtitle) inspector.appendChild(el('p', '', node.subtitle));
      inspector.appendChild(el('p', '', '소유: ' + (node.owner || '—')));
      var links = el('p', 'arch-graph-links');
      Object.keys(node.links).sort().forEach(function (key) {
        var link = el('a', '', { wiki: '위키', source: '근거', page: '페이지' }[key]);
        link.href = node.links[key]; links.appendChild(link);
      });
      inspector.appendChild(links);
      var metrics = el('dl', 'arch-graph-metrics');
      Object.keys(node.metrics).sort().forEach(function (key) {
        metrics.appendChild(el('dt', '', key)); metrics.appendChild(el('dd', '', node.metrics[key]));
      });
      inspector.appendChild(metrics);
      Object.keys(node.detail).sort().forEach(function (key) {
        var detail = el('details'); detail.appendChild(el('summary', '', key));
        var value = node.detail[key]; detail.appendChild(el('pre', '', typeof value === 'string' ? value : JSON.stringify(value, null, 2)));
        inspector.appendChild(detail);
      });
      function relations(label, edges, incomingDirection) {
        inspector.appendChild(el('h4', '', label + ' (' + edges.length + ')'));
        var list = el('ul', 'arch-graph-relations');
        edges.forEach(function (edge) {
          var id = incomingDirection ? edge.source : edge.target, item = el('li');
          item.appendChild(button(nodes.get(id).label, function () {
            activeLanes.add(nodes.get(id).lane);
            chips.forEach(function (chip) { chip.button.setAttribute('aria-pressed', String(chip.active.has(chip.id))); });
            select(id, true, true);
          }));
          item.appendChild(el('span', '', ' · ' + edgeKinds.get(edge.kind).label + (edge.label ? ' · ' + edge.label : '')));
          if (edge.evidence) item.appendChild(el('code', '', edge.evidence));
          list.appendChild(item);
        });
        inspector.appendChild(list);
      }
      relations('들어오는 관계', incoming.get(node.id), true); relations('나가는 관계', outgoing.get(node.id), false);
    }
    function runSearch() {
      var terms = norm(search.value).split(/\s+/).filter(Boolean);
      hits = graph.nodes.slice().sort(byId).filter(function (node) {
        var text = norm([node.label, node.id, node.subtitle, node.owner, kinds.get(node.kind).label, JSON.stringify(node.detail)].join(' '));
        return terms.length && activeLanes.has(node.lane) && terms.every(function (term) { return text.indexOf(term) >= 0; });
      }).map(function (node) { return node.id; });
      hitIndex = hits.length ? 0 : -1;
      if (hits.length) select(hits[0], true, false); else update();
      status.textContent = terms.length ? '검색 결과 ' + hits.length + '개' : '검색어를 지웠습니다.';
    }
    function nextHit() {
      if (!hits.length) return;
      hitIndex = (hitIndex + 1) % hits.length; select(hits[hitIndex], true, false);
      status.textContent = '검색 결과 ' + (hitIndex + 1) + '/' + hits.length + ': ' + nodes.get(hits[hitIndex]).label;
    }
    function reset() {
      graph.lanes.forEach(function (lane) { activeLanes.add(lane.id); });
      graph.edge_kinds.forEach(function (kind) { activeEdges.add(kind.id); });
      chips.forEach(function (chip) { chip.button.setAttribute('aria-pressed', 'true'); });
      search.value = ''; hits = []; hitIndex = -1; mode.value = 'one'; clearSelection(); fit();
    }
  }

  function boot() {
    Array.prototype.forEach.call(doc.querySelectorAll('.arch-graph-host'), function (host) { init(host); });
  }
  if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', boot); else boot();
}());
