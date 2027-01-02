/* 智慧停车场监控系统 · 监控大屏前端（零构建、零外部依赖） */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = {
    ws: null, reconnectDelay: 1000,
    history: [], alarms: [], messages: [], services: {},
    snapshotPage: 1, snapshotPageSize: 64, snapshotPages: 1, snapshotTotal: 0,
    cameraUrl: '', cameraTimer: null,
    optimisticLight: null, optimisticLightUntil: 0,
    optimisticBrightness: null, optimisticBrightnessUntil: 0,
    optimisticGate: null, optimisticGateUntil: 0,
    lastAlertId: null,
  };

  // ------------------------------------------------------------------ 工具
  function toast(msg, isErr) {
    const el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.className = 'toast' + (isErr ? ' err' : '');
    clearTimeout(el.__timer);
    el.__timer = setTimeout(() => { el.className = 'toast hidden'; }, 3200);
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, opts);
    const json = await res.json();
    if (json.code !== 0) throw new Error(json.msg || ('接口错误 code=' + json.code));
    return json.data;
  }

  function fmtTime(s) {
    if (!s) return '-';
    return String(s).replace(/^\d{4}-/, '');
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }
  function setPill(el, text, cls) {
    if (!el) return;
    el.textContent = text;
    el.className = 'pill ' + (cls || '');
  }
  function showAlertBanner(alert) {
    if (!alert || alert.id === state.lastAlertId) return;
    state.lastAlertId = alert.id;
    const banner = $('alert-banner');
    $('alert-text').textContent = '⚠ ' + alert.message + (alert.time ? '  ·  ' + fmtTime(alert.time) : '');
    banner.classList.remove('hidden');
    clearTimeout(banner.__timer);
    banner.__timer = setTimeout(() => banner.classList.add('hidden'), 9000);
  }

  // ------------------------------------------------------------------ 视频流
  function markCameraOffline() {
    const ph = $('camera-placeholder');
    const tag = $('camera-stream-state');
    if (ph) ph.classList.add('show');
    if (tag) { tag.textContent = '离线'; tag.className = 'tag tag-err'; }
  }
  function bindCamera(url) {
    const img = $('camera-stream');
    const ph = $('camera-placeholder');
    const tag = $('camera-stream-state');
    if (!img || !ph) return;
    clearTimeout(state.cameraTimer);
    state.cameraTimer = null;
    if (!url) {
      img.removeAttribute('src');
      ph.classList.add('show');
      if (tag) { tag.textContent = '未配置'; tag.className = 'tag tag-err'; }
      return;
    }
    if (tag) { tag.textContent = '连接中'; tag.className = 'tag'; }
    ph.classList.add('show');
    img.onerror = function () {
      clearTimeout(state.cameraTimer);
      state.cameraTimer = null;
      markCameraOffline();
    };
    img.onload = function () {
      clearTimeout(state.cameraTimer);
      state.cameraTimer = null;
      ph.classList.remove('show');
      if (tag) { tag.textContent = '在线'; tag.className = 'tag tag-ok'; }
    };
    img.src = url + (url.indexOf('?') >= 0 ? '&' : '?') + '_t=' + Date.now();
    state.cameraTimer = setTimeout(function () {
      state.cameraTimer = null;
      markCameraOffline();
      try { img.removeAttribute('src'); } catch (e) { /* ignore */ }
    }, 4000);
  }

  // ------------------------------------------------------------------ 现场仿真
  function updateLightVisual(light) {
    light = light || {};
    const on = !!light.lightStatus;
    const b = Math.max(0, Math.min(100, Number(light.lightBrightness) || 0));
    const bulb = $('bulb-svg');
    if (bulb) {
      bulb.classList.toggle('on', on);
      const glass = bulb.querySelector('.bulb-glass');
      if (glass) glass.style.opacity = on ? String(0.35 + b / 100 * 0.65) : '1';
      bulb.style.filter = on ? 'drop-shadow(0 0 ' + (6 + b * 0.22) + 'px rgba(250,204,21,.9))' : '';
    }
    setPill($('sim-light-status'), on ? '已点亮' : '已熄灭', on ? 'ok' : 'pill-dim');
    const bEl = $('sim-light-brightness');
    if (bEl) bEl.textContent = b;
    const fill = $('sim-brightness-fill');
    if (fill) fill.style.width = (on ? b : 0) + '%';
    const range = $('brightness-range');
    if (range && document.activeElement !== range) range.value = b;
  }

  function updateGateVisual(access) {
    access = access || {};
    const open = !!access.gateStatus;
    const arm = $('gate-arm');
    if (arm) arm.classList.toggle('open', open);
    const svg = $('gate-svg');
    if (svg) svg.classList.toggle('open', open);
    setPill($('sim-gate-status'), open ? '抬杆中' : '已落杆', open ? 'ok' : 'pill-dim');
  }

  function setGauge(id, value, max) {
    const el = $(id);
    if (!el) return;
    const v = Number(value);
    const m = Number(max);
    if (!Number.isFinite(v) || !Number.isFinite(m) || m <= 0) {
      el.style.strokeDashoffset = '238.76';
      return;
    }
    const pct = Math.max(0, Math.min(1, v / m));
    el.style.strokeDashoffset = String(238.76 * (1 - pct));
  }

  function showQueryResult(serviceId, properties, simulated) {
    const el = $('query-result');
    if (!el) return;
    const badge = simulated
      ? '<span class="tag tag-warn">本地缓存（非实时）</span>'
      : '<span class="tag">实时</span>';
    el.innerHTML = '<div class="query-result-head"><b>' + esc(serviceId) + '</b>' + badge + '</div>' +
      '<pre>' + esc(JSON.stringify(properties || {}, null, 2)) + '</pre>';
  }

  // ------------------------------------------------------------------ 状态渲染
  function renderStatus(payload) {
    if (!payload) return;
    const svc = payload.services || {};
    const light = svc.LightMonitorControl || {};
    const fire = svc.FireMonitorControl || {};
    const smoke = svc.SmokeMonitorControl || {};
    const access = svc.VehicleAccessMonitorControl || {};
    const veh = svc.VehicleMonitorControl || {};
    const env = svc.EnvironmentMonitorControl || {};
    const alarm = svc.AlarmMonitorControl || {};
    state.services = svc;

    // 操作后的本地立即反馈：在设备回包前短暂保持乐观状态，避免动画被旧消息打回去
    const nowMs = Date.now();
    let lightStatus = !!light.lightStatus;
    let lightBrightness = Number(light.lightBrightness) || 0;
    if (state.optimisticLight !== null && nowMs < state.optimisticLightUntil) {
      if (!!light.lightStatus === state.optimisticLight) {
        state.optimisticLight = null;
        state.optimisticLightUntil = 0;
      } else {
        lightStatus = state.optimisticLight;
      }
    } else {
      state.optimisticLight = null;
      state.optimisticLightUntil = 0;
    }
    if (state.optimisticBrightness !== null && nowMs < state.optimisticBrightnessUntil) {
      if (Number(light.lightBrightness) === state.optimisticBrightness) {
        state.optimisticBrightness = null;
        state.optimisticBrightnessUntil = 0;
      } else {
        lightBrightness = state.optimisticBrightness;
      }
    } else {
      state.optimisticBrightness = null;
      state.optimisticBrightnessUntil = 0;
    }
    let gateStatus = !!access.gateStatus;
    if (state.optimisticGate !== null && nowMs < state.optimisticGateUntil) {
      if (!!access.gateStatus === state.optimisticGate) {
        state.optimisticGate = null;
        state.optimisticGateUntil = 0;
      } else {
        gateStatus = state.optimisticGate;
      }
    } else {
      state.optimisticGate = null;
      state.optimisticGateUntil = 0;
    }
    const lightView = Object.assign({}, light, { lightStatus, lightBrightness });
    const accessView = Object.assign({}, access, { gateStatus });

    // 顶栏 KPI
    $('kpi-temp').textContent = env.temperature != null ? env.temperature : '-';
    $('kpi-hum').textContent = env.humid != null ? env.humid : '-';
    $('kpi-ambient').textContent = env.ambientLight != null ? env.ambientLight : '-';
    $('kpi-total-spots').textContent = env.totalSpots != null ? env.totalSpots : '-';
    $('kpi-free-spots').textContent = env.freeSpots != null ? env.freeSpots : '-';
    $('kpi-free-spots').style.color = Number(env.freeSpots) === 0 ? 'var(--red)' : 'var(--green)';
    $('kpi-smoke').textContent = smoke.smokeStatus ? '有烟' : '正常';
    $('kpi-smoke').style.color = smoke.smokeStatus ? 'var(--red)' : 'var(--green)';
    $('kpi-gate').textContent = gateStatus ? '开启' : '关闭';
    $('kpi-gate').style.color = gateStatus ? 'var(--green)' : 'var(--dim)';

    // 状态总览
    setPill($('st-light'), lightStatus ? '已点亮' : '已熄灭', lightStatus ? 'ok' : '');
    $('st-brightness').textContent = lightBrightness != null ? lightBrightness : '-';
    setPill($('st-fire'), fire.fireStatus ? '检测到火焰' : '无火焰',
      fire.fireStatus ? 'bad' : 'ok');
    setPill($('st-alarm'), alarm.alarmActive ? '报警中' : '无报警',
      alarm.alarmActive ? 'warn' : 'pill-dim');
    setPill($('st-smoke'), smoke.smokeStatus ? '检测到烟雾' : '无烟雾',
      smoke.smokeStatus ? 'bad' : 'ok');
    setPill($('st-gate'), gateStatus ? '抬杆开启' : '落杆关闭', gateStatus ? 'ok' : '');
    $('st-plate').textContent = access.plateNumber || '-';
    $('st-platetime').textContent = access.eventTime ? fmtTime(access.eventTime) : '-';
    setPill($('st-regular'), veh.parkingRegular === false ? '违规停车' : '停车正常',
      veh.parkingRegular === false ? 'bad' : 'ok');
    $('st-illegal').textContent = veh.illegalPlate || '-';

    // 现场仿真：灯泡、道闸和仪表盘
    updateLightVisual(lightView);
    updateGateVisual(accessView);
    setGauge('gauge-temp', env.temperature, 50);
    setGauge('gauge-hum', env.humid, 100);
    setGauge('gauge-ambient', env.ambientLight, 100);
    const totalSpots = Number(env.totalSpots) || 0;
    const freeSpots = Number(env.freeSpots) || 0;
    setGauge('gauge-free', freeSpots, totalSpots || 1);
    $('gauge-temp-value').textContent = env.temperature != null ? env.temperature : '-';
    $('gauge-hum-value').textContent = env.humid != null ? env.humid : '-';
    $('gauge-ambient-value').textContent = env.ambientLight != null ? env.ambientLight : '-';
    $('gauge-free-value').textContent = env.freeSpots != null ? env.freeSpots : '-';
    $('gauge-free-total').textContent = totalSpots || '-';

    // 模式与连接
    const mode = payload.mode || {};
    const modeNames = { local_mock: '本地模拟', gateway_direct: '网关直连', huawei_cloud: '华为云 IoTDA' };
    $('mode-badge').textContent = modeNames[payload.app_mode] || payload.app_mode || '-';
    $('mode-badge').className = 'badge' + (payload.cloud_connected ? ' on' : ' off');
    $('conn-badge').textContent = payload.cloud_connected ? '数据在线' : '数据源异常';
    $('conn-badge').className = 'badge' + (payload.cloud_connected ? ' on' : ' off');

    const amqp = payload.amqp || {};
    const amqpBadge = $('amqp-badge');
    if (amqpBadge) {
      if (!amqp.enabled) {
        amqpBadge.textContent = 'AMQP 未启用';
        amqpBadge.className = 'badge';
      } else if (amqp.connected) {
        amqpBadge.textContent = 'AMQP 已连接';
        amqpBadge.className = 'badge on';
      } else {
        amqpBadge.textContent = 'AMQP 重连中';
        amqpBadge.className = 'badge off';
      }
      amqpBadge.title = amqp.error || (amqp.queue_name || '');
    }

    // 只有一个 CSI 摄像头
    const streams = payload.streams || {};
    const cameraUrl = streams.camera_url || streams.lot_url || streams.gate_url || '';
    if (cameraUrl !== state.cameraUrl) {
      state.cameraUrl = cameraUrl;
      bindCamera(cameraUrl);
    }

    // 审核日志
    const logs = payload.logs || [];
    $('log-list').innerHTML = logs.length
      ? logs.slice().reverse().map((l) =>
          '<li><span class="time">' + esc(fmtTime(l.time)) + '</span>' +
          '<span class="' + (l.level === 'warn' ? 'tag-warn' : 'tag-ok') + '">' +
          esc(l.message) + '</span></li>').join('')
      : '<li class="empty">等待事件…</li>';

    if (payload.latest_alert) {
      const previousAlertId = state.lastAlertId;
      showAlertBanner(payload.latest_alert);
      if (previousAlertId !== payload.latest_alert.id) refreshLists();
    }
  }

  // ------------------------------------------------------------------ ECharts 环境趋势
  let envChart = null;
  function renderChart(points) {
    const el = $('chart');
    if (!el) return;
    if (!window.echarts) {
      el.innerHTML = '<div class="empty">ECharts 未加载</div>';
      return;
    }
    if (!envChart) envChart = window.echarts.init(el, null, { renderer: 'canvas' });
    const data = points || [];
    const labels = data.map((p) => (fmtTime(p.created_at).split(' ')[1] || fmtTime(p.created_at)));
    const temp = data.map((p) => p.temperature != null ? Number(p.temperature) : null);
    const hum = data.map((p) => p.humidity != null ? Number(p.humidity) : null);
    const amb = data.map((p) => p.ambient_light != null ? Number(p.ambient_light) : null);
    const empty = data.length < 2;

    envChart.setOption({
      animationDuration: 350,
      color: ['#ef4444', '#3b82f6', '#f59e0b'],
      tooltip: {
        trigger: 'axis',
        backgroundColor: '#ffffff',
        borderColor: '#e5e9f0',
        textStyle: { color: '#182233', fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: '#cbd5e1' } },
      },
      legend: {
        top: 0, right: 0, itemWidth: 14, itemHeight: 8,
        textStyle: { color: '#64748b', fontSize: 11 },
      },
      grid: { left: 48, right: 56, top: 46, bottom: 30 },
      xAxis: {
        type: 'category', boundaryGap: false, data: labels,
        axisLine: { lineStyle: { color: '#dbe3ee' } },
        axisTick: { show: false },
        axisLabel: { color: '#94a3b8', fontSize: 10, hideOverlap: true },
      },
      yAxis: [
        {
          type: 'value', name: '温度 ℃', min: 0, max: 50,
          nameTextStyle: { color: '#94a3b8', fontSize: 10 },
          axisLabel: { color: '#94a3b8', fontSize: 10 },
          splitLine: { lineStyle: { color: '#eef2f7' } },
        },
        {
          type: 'value', name: '湿度 / 光照 %', min: 0, max: 100,
          nameTextStyle: { color: '#94a3b8', fontSize: 10 },
          axisLabel: { color: '#94a3b8', fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '温度', type: 'line', smooth: true, symbol: 'none',
          yAxisIndex: 0, data: temp,
          lineStyle: { width: 2.4, color: '#ef4444' },
          areaStyle: { color: new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(239,68,68,.18)' }, { offset: 1, color: 'rgba(239,68,68,0)' },
          ]) },
        },
        {
          name: '湿度', type: 'line', smooth: true, symbol: 'none',
          yAxisIndex: 1, data: hum,
          lineStyle: { width: 2.2, color: '#3b82f6' },
          areaStyle: { color: new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(59,130,246,.14)' }, { offset: 1, color: 'rgba(59,130,246,0)' },
          ]) },
        },
        {
          name: '环境光', type: 'line', smooth: true, symbol: 'none',
          yAxisIndex: 1, data: amb,
          lineStyle: { width: 2.2, color: '#f59e0b' },
          areaStyle: { color: new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(245,158,11,.13)' }, { offset: 1, color: 'rgba(245,158,11,0)' },
          ]) },
        },
      ],
      graphic: empty ? [{
        type: 'text', left: 'center', top: 'middle',
        style: { text: '等待时序数据…', fill: '#94a3b8', font: '13px sans-serif' },
      }] : [],
    }, true);
  }

  // ------------------------------------------------------------------ 列表数据
  function renderSnapshotPager() {
    const el = $('snapshot-pager');
    if (!el) return;
    const page = state.snapshotPage || 1;
    const pages = state.snapshotPages || 1;
    const total = state.snapshotTotal || 0;
    if (pages <= 1) {
      el.innerHTML = '<span class="pager-info">共 ' + total + ' 张抓拍 · 每页最多 64 张</span>';
      return;
    }
    el.innerHTML =
      '<button class="pager-btn" ' + (page <= 1 ? 'disabled' : '') +
      ' onclick="App.snapshotPage(' + (page - 1) + ')">‹</button>' +
      '<span class="pager-info">第 ' + page + ' / ' + pages + ' 页 · 共 ' + total + ' 张</span>' +
      '<button class="pager-btn" ' + (page >= pages ? 'disabled' : '') +
      ' onclick="App.snapshotPage(' + (page + 1) + ')">›</button>';
  }

  async function refreshLists() {
    try {
      const [alarms, history, messages, whitelist, records, gallery, status] = await Promise.all([
        api('/api/alarms?limit=30'), api('/api/history?limit=60'),
        api('/api/messages?limit=25'), api('/api/whitelist'), api('/api/records?limit=30'),
        api('/api/snapshot-gallery?page=' + state.snapshotPage + '&page_size=' + state.snapshotPageSize),
        api('/api/status'),
      ]);
      // HTTP 兜底刷新状态，WebSocket 断线时温度/湿度也不会停在旧值。
      if (status) renderStatus(status);
      state.alarms = alarms;
      state.messages = messages;
      $('alarm-list').innerHTML = alarms.length
        ? alarms.map((a) =>
            '<li><span class="time">' + esc(fmtTime(a.created_at)) + '</span>' +
            '<span>' + esc(a.message) + '</span></li>').join('')
        : '<li class="empty">暂无告警</li>';
      const snapshots = (gallery && gallery.items) || [];
      state.snapshotPage = (gallery && gallery.page) || 1;
      state.snapshotPages = (gallery && gallery.pages) || 1;
      state.snapshotTotal = (gallery && gallery.total) || 0;
      $('snapshot-list').innerHTML = snapshots.length
        ? snapshots.map((a) => {
            const url = a.snapshot_url || ('/api/snapshots/' + encodeURIComponent(a.snapshot || ''));
            const plate = a.plate_number || '未识别车牌';
            const when = a.event_time || a.created_at;
            return '<div class="snapshot-item">' +
              '<a class="snapshot-link" href="' + esc(url) + '" target="_blank" rel="noopener">' +
              '<img class="snapshot-img" loading="lazy" src="' + esc(url) + '"' +
              ' onerror="this.onerror=null;this.src=\'/static/snapshot-placeholder.svg\';" alt="违规抓拍" /></a>' +
              '<div class="snapshot-meta"><span class="snapshot-plate">' + esc(plate) + '</span>' +
              '<span class="snapshot-time">' + esc(fmtTime(when)) + '</span></div></div>';
          }).join('')
        : '<div class="empty">暂无违规抓拍</div>';
      renderSnapshotPager();
      renderChart(history);
      $('message-list').innerHTML = messages.length
        ? messages.map((m) =>
            '<li><div class="msg-meta ' + (m.direction === 'downlink' ? 'dir-dl' : 'dir-ul') + '">' +
            esc(m.direction === 'downlink' ? '下行 ↓' : '上行 ↑') + ' ' + esc(m.msg_type) +
            ' · ' + esc(fmtTime(m.created_at)) + '</div>' +
            '<span class="msg-json">' + esc(JSON.stringify(m.payload)) + '</span></li>').join('')
        : '<li class="empty">等待消息…</li>';
      $('wl-list').innerHTML = whitelist.length
        ? whitelist.map((w) =>
            '<li class="wl-row"><span class="plate">' + esc(w.plate_number) + '</span>' +
            '<span class="owner">' + esc(w.owner_name || '未填写车主') + '</span>' +
            '<button class="del" title="删除" onclick="App.deleteWhitelist(\'' +
            esc(w.plate_number).replace(/'/g, "\\'") + '\')">✕</button></li>').join('')
        : '<li class="empty">暂无白名单</li>';
      $('records-table').querySelector('tbody').innerHTML = records.length
        ? records.map((r) =>
            '<tr><td>' + esc(r.plate_number) + '</td>' +
            '<td class="' + (r.status === 'IN' ? 'st-in' : 'st-out') + '">' +
            (r.status === 'IN' ? '在场' : '已出场') + '</td>' +
            '<td>' + esc(fmtTime(r.entry_time)) + '</td>' +
            '<td>' + esc(r.exit_time ? fmtTime(r.exit_time) : '-') + '</td>' +
            '<td>' + (r.duration_sec ? r.duration_sec + 's' : '-') + '</td>' +
            '<td>' + (r.fee ? r.fee.toFixed(2) + ' 元' : '0.00') + '</td></tr>').join('')
        : '<tr><td colspan="6" class="empty">暂无记录</td></tr>';
    } catch (e) {
      // 列表刷新失败不打断大屏渲染
    }
  }

  // ------------------------------------------------------------------ WebSocket
  function connectWS() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(proto + '://' + location.host + '/ws/live');
    state.ws = ws;
    ws.onopen = function () {
      state.reconnectDelay = 1000;
      $('conn-badge').textContent = '实时已连接';
      $('conn-badge').className = 'badge on';
    };
    ws.onmessage = function (ev) {
      try { renderStatus(JSON.parse(ev.data)); } catch (e) { /* ignore */ }
    };
    ws.onclose = function () {
      $('conn-badge').textContent = '重连中…';
      $('conn-badge').className = 'badge off';
      setTimeout(connectWS, state.reconnectDelay);
      state.reconnectDelay = Math.min(state.reconnectDelay * 2, 15000);
    };
    ws.onerror = function () { ws.close(); };
  }

  // ------------------------------------------------------------------ 对外动作
  const App = {
    optimisticLight(on) {
      state.optimisticLight = !!on;
      state.optimisticLightUntil = Date.now() + 2500;
      const light = Object.assign({}, state.services.LightMonitorControl || {}, { lightStatus: !!on });
      updateLightVisual(light);
      setPill($('st-light'), on ? '已点亮' : '已熄灭', on ? 'ok' : '');
      $('st-brightness').textContent = light.lightBrightness != null ? light.lightBrightness : '-';
    },
    optimisticBrightness(value) {
      const v = Math.max(0, Math.min(100, Number(value) || 0));
      state.optimisticBrightness = v;
      state.optimisticBrightnessUntil = Date.now() + 2500;
      const current = state.services.LightMonitorControl || {};
      const on = state.optimisticLight !== null ? state.optimisticLight : !!current.lightStatus;
      updateLightVisual({ lightStatus: on, lightBrightness: v });
      $('st-brightness').textContent = v;
    },
    optimisticGate() {
      state.optimisticGate = true;
      state.optimisticGateUntil = Date.now() + 3000;
      updateGateVisual({ gateStatus: true });
      setPill($('st-gate'), '抬杆开启', 'ok');
      $('kpi-gate').textContent = '开启';
      $('kpi-gate').style.color = 'var(--green)';
    },
    async command(serviceId, commandName, paras) {
      if (serviceId === 'LightMonitorControl') {
        if (commandName === 'LIGHT_SWITCH') this.optimisticLight(!!(paras && paras.switch));
        else if (commandName === 'LIGHT_SWITCH_BRIGHTNESS') this.optimisticBrightness(Number((paras && paras.brightness) || 0));
      } else if (serviceId === 'VehicleAccessMonitorControl' && commandName === 'GEAR_OPEN') {
        this.optimisticGate();
      }
      try {
        const data = await api('/api/command', {
          method: 'POST',
          body: { service_id: serviceId, command_name: commandName, paras: paras || {} },
        });
        const content = data && data.response && data.response.paras
          ? data.response.paras.content : '';
        toast('命令已下发：' + commandName +
          (content ? ' · ' + content : (data && data.command_id ? '（云端已受理）' : '')),
          content === 'FAIL!');
      } catch (e) { toast(e.message, true); }
    },
    setBrightness() {
      const value = Number($('brightness-range').value || 0);
      this.command('LightMonitorControl', 'LIGHT_SWITCH_BRIGHTNESS', { brightness: value });
    },
    async query(serviceId) {
      try {
        const data = await api('/api/query/' + serviceId, { method: 'POST' });
        const properties = (data && data.properties) || {};
        if (state.services[serviceId]) {
          state.services[serviceId] = Object.assign({}, state.services[serviceId], properties);
        }
        showQueryResult(serviceId, properties, false);
        toast(serviceId + ' 实时查询成功');
      } catch (e) {
        const cached = state.services[serviceId];
        if (cached) {
          showQueryResult(serviceId, cached, true);
          toast(serviceId + ' 实时查询失败，以下仅为本地缓存值（非实时）', true);
        } else {
          toast(serviceId + ' 实时查询失败：' + e.message, true);
        }
      }
    },
    async demo(kind, extra) {
      try {
        const data = await api('/api/demo/event', {
          method: 'POST', body: Object.assign({ kind: kind }, extra || {}),
        });
        const pr = data.plate_result;
        toast(pr && pr.message ? pr.message : '演示事件已上报：' + kind);
        refreshLists();
      } catch (e) { toast(e.message, true); }
    },
    async addWhitelist(ev) {
      ev.preventDefault();
      try {
        await api('/api/whitelist', {
          method: 'POST',
          body: {
            plate_number: $('wl-plate').value.trim(),
            owner_name: $('wl-owner').value.trim(),
          },
        });
        $('wl-plate').value = '';
        $('wl-owner').value = '';
        toast('白名单已添加');
        refreshLists();
      } catch (e) { toast(e.message, true); }
      return false;
    },
    async deleteWhitelist(plate) {
      try {
        await api('/api/whitelist/' + encodeURIComponent(plate), { method: 'DELETE' });
        toast('已删除白名单：' + plate);
        refreshLists();
      } catch (e) { toast(e.message, true); }
    },
    snapshotPage(page) {
      const p = Math.max(1, Math.min(state.snapshotPages || 1, Number(page) || 1));
      state.snapshotPage = p;
      refreshLists();
    },
    retryStream() {
      bindCamera(state.cameraUrl);
    },
  };
  window.App = App;

  // ------------------------------------------------------------------ 启动
  $('alert-close').addEventListener('click', () => $('alert-banner').classList.add('hidden'));
  const brightnessRange = $('brightness-range');
  if (brightnessRange) {
    brightnessRange.addEventListener('input', () => {
      const light = state.services.LightMonitorControl || {};
      const on = state.optimisticLight !== null ? state.optimisticLight : !!light.lightStatus;
      updateLightVisual({ lightStatus: on, lightBrightness: Number(brightnessRange.value || 0) });
    });
  }
  setInterval(() => {
    $('clock').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }, 1000);
  setInterval(refreshLists, 2000);

  api('/api/status').then(renderStatus).catch(() => {});
  refreshLists();
  connectWS();
})();
