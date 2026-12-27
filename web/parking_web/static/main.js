/* 智慧停车场监控系统 · 监控大屏前端（零构建、零外部依赖） */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = {
    ws: null, reconnectDelay: 1000,
    history: [], alarms: [], messages: [],
    streams: {}, lastAlertId: null,
    streamRetry: { gate: 0, lot: 0 },
    streamTimers: { gate: null, lot: null },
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
  function markStreamOffline(key) {
    const ph = $(key + '-placeholder');
    const tag = $(key + '-stream-state');
    if (ph) ph.classList.add('show');
    if (tag) { tag.textContent = '离线'; tag.className = 'tag tag-err'; }
  }
  function bindStream(key, url) {
    const img = $(key + '-stream');
    const ph = $(key + '-placeholder');
    const tag = $(key + '-stream-state');
    if (!img || !ph) return;
    clearTimeout(state.streamTimers[key]);
    if (!url) {
      img.removeAttribute('src');
      ph.classList.add('show');
      if (tag) { tag.textContent = '未配置'; tag.className = 'tag tag-err'; }
      return;
    }
    if (tag) { tag.textContent = '连接中'; tag.className = 'tag'; }
    img.onerror = function () {
      clearTimeout(state.streamTimers[key]);
      markStreamOffline(key);
    };
    img.onload = function () {
      clearTimeout(state.streamTimers[key]);
      ph.classList.remove('show');
      if (tag) { tag.textContent = '在线'; tag.className = 'tag'; }
      state.streamRetry[key] = 0;
    };
    img.src = url + (url.indexOf('?') >= 0 ? '&' : '?') + '_t=' + Date.now();
    state.streamTimers[key] = setTimeout(function () {
      state.streamTimers[key] = null;
      markStreamOffline(key);
      try { img.removeAttribute('src'); } catch (e) { /* ignore */ }
    }, 4000);
  }

  // ------------------------------------------------------------------ 状态渲染
  function renderStatus(payload) {
    if (!payload) return;
    const svc = payload.services || {};
    const light = svc.LightMonitor || {};
    const fire = svc.FireMonitor || {};
    const smoke = svc.SmokeMonitor || {};
    const access = svc.VehicleAccessMonitor || {};
    const veh = svc.VehicleMonitor || {};
    const env = svc.EnvironmentMonitor || {};
    const alarm = svc.AlarmMonitor || {};

    // 顶栏 KPI
    $('kpi-free').textContent = env.freeSpots != null ? env.freeSpots : '-';
    $('kpi-total').textContent = env.totalSpots != null ? env.totalSpots : '-';
    $('kpi-temp').textContent = env.temperature != null ? env.temperature : '-';
    $('kpi-hum').textContent = env.humid != null ? env.humid : '-';
    $('kpi-ambient').textContent = env.ambientLight != null ? env.ambientLight : '-';
    $('kpi-smoke').textContent = smoke.smokeStatus ? '有烟' : '正常';
    $('kpi-smoke').style.color = smoke.smokeStatus ? 'var(--red)' : 'var(--green)';
    $('kpi-gate').textContent = access.gateStatus ? '开启' : '关闭';
    $('kpi-gate').style.color = access.gateStatus ? 'var(--green)' : 'var(--dim)';

    // 状态总览
    setPill($('st-light'), light.lightStatus ? '已点亮' : '已熄灭',
      light.lightStatus ? 'ok' : '');
    $('st-brightness').textContent = light.lightBrightness != null ? light.lightBrightness : '-';
    setPill($('st-fire'), fire.fireStatus ? '检测到火焰' : '无火焰',
      fire.fireStatus ? 'bad' : 'ok');
    setPill($('st-alarm'), alarm.alarmActive ? '报警中' : '无报警',
      alarm.alarmActive ? 'warn' : 'pill-dim');
    setPill($('st-smoke'), smoke.smokeStatus ? '检测到烟雾' : '无烟雾',
      smoke.smokeStatus ? 'bad' : 'ok');
    setPill($('st-gate'), access.gateStatus ? '抬杆开启' : '落杆关闭',
      access.gateStatus ? 'ok' : '');
    $('st-plate').textContent = access.plateNumber || '-';
    $('st-platetime').textContent = access.eventTime ? fmtTime(access.eventTime) : '-';
    setPill($('st-regular'), veh.parkingRegular === false ? '违规停车' : '停车正常',
      veh.parkingRegular === false ? 'bad' : 'ok');
    $('st-illegal').textContent = veh.illegalPlate || '-';

    // 模式与连接
    const mode = payload.mode || {};
    const modeNames = { local_mock: '本地模拟', gateway_direct: '网关直连', huawei_cloud: '华为云 IoTDA' };
    $('mode-badge').textContent = modeNames[payload.app_mode] || payload.app_mode || '-';
    $('mode-badge').className = 'badge' + (payload.cloud_connected ? ' on' : ' off');
    $('conn-badge').textContent = payload.cloud_connected ? '数据在线' : '数据源异常';
    $('conn-badge').className = 'badge' + (payload.cloud_connected ? ' on' : ' off');

    // 流地址
    const streams = payload.streams || {};
    if (JSON.stringify(streams) !== JSON.stringify(state.streams)) {
      state.streams = streams;
      bindStream('gate', streams.gate_url);
      bindStream('lot', streams.lot_url);
    }

    // 车位可视化
    const total = Number(env.totalSpots || 0);
    const free = Number(env.freeSpots || 0);
    const spotsEl = $('spots');
    if (total > 0 && spotsEl.childElementCount !== total) {
      spotsEl.innerHTML = '';
      for (let i = 1; i <= total; i++) {
        const d = document.createElement('div');
        d.className = 'spot';
        spotsEl.appendChild(d);
      }
    }
    if (total > 0) {
      const used = Math.max(0, Math.min(total, total - free));
      Array.from(spotsEl.children).forEach((node, i) => {
        node.className = 'spot ' + (i < used ? 'used' : 'free');
        node.textContent = String(i + 1).padStart(2, '0');
      });
      $('spots-hint').textContent = '总计 ' + total + ' 个车位，已占用 ' + used + '，空闲 ' + free;
    }

    // 审核日志
    const logs = payload.logs || [];
    $('log-list').innerHTML = logs.length
      ? logs.slice().reverse().map((l) =>
          '<li><span class="time">' + esc(fmtTime(l.time)) + '</span>' +
          '<span class="' + (l.level === 'warn' ? 'tag-warn' : 'tag-ok') + '">' +
          esc(l.message) + '</span></li>').join('')
      : '<li class="empty">等待事件…</li>';

    showAlertBanner(payload.latest_alert);
  }

  // ------------------------------------------------------------------ Canvas 曲线
  function renderChart(points) {
    const canvas = $('chart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const W = canvas.width, H = canvas.height;
    const pad = { l: 38, r: 14, t: 20, b: 26 };
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = '#0e1729';
    ctx.fillRect(0, 0, W, H);

    const series = [
      { key: 'temperature', label: '温度 ℃', color: '#f87171', min: 0, max: 50 },
      { key: 'humidity', label: '湿度 %', color: '#38bdf8', min: 0, max: 100 },
      { key: 'ambient_light', label: '环境光 %', color: '#fbbf24', min: 0, max: 100 },
      { key: 'free_spots', label: '空车位', color: '#34d399', min: 0, max: 100 },
    ];
    series.forEach((s, idx) => {
      const x = pad.l + idx * 165;
      ctx.fillStyle = s.color;
      ctx.fillRect(x, 5, 10, 3);
      ctx.fillStyle = '#8da0bd';
      ctx.font = '11px sans-serif';
      ctx.fillText(s.label, x + 14, 10);
    });

    // 网格
    ctx.strokeStyle = 'rgba(38,53,82,.8)';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad.t + (H - pad.t - pad.b) * i / 4;
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(W - pad.r, y); ctx.stroke();
      ctx.fillStyle = '#64748b';
      ctx.font = '10px Consolas, monospace';
      ctx.fillText(String(100 - i * 25), 6, y + 3);
    }
    if (!points || points.length < 2) {
      ctx.fillStyle = '#8da0bd';
      ctx.font = '13px sans-serif';
      ctx.fillText('等待时序数据…', W / 2 - 45, H / 2);
      return;
    }
    const n = points.length;
    const xAt = (i) => pad.l + (W - pad.l - pad.r) * i / (n - 1);
    const yAt = (v, s) => {
      const p = Math.max(0, Math.min(1, (Number(v || 0) - s.min) / (s.max - s.min)));
      return H - pad.b - (H - pad.t - pad.b) * p;
    };
    series.forEach((s) => {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      points.forEach((pt, i) => {
        const x = xAt(i), y = yAt(pt[s.key], s);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
    ctx.fillStyle = '#64748b';
    ctx.font = '10px Consolas, monospace';
    ctx.fillText(fmtTime(points[0].created_at).slice(0, 8), pad.l, H - 7);
    ctx.fillText(fmtTime(points[n - 1].created_at).slice(0, 8), W - pad.r - 65, H - 7);
  }

  // ------------------------------------------------------------------ 列表数据
  async function refreshLists() {
    try {
      const [alarms, history, messages, whitelist, records] = await Promise.all([
        api('/api/alarms?limit=30'), api('/api/history?limit=30'),
        api('/api/messages?limit=25'), api('/api/whitelist'), api('/api/records?limit=30'),
      ]);
      state.alarms = alarms;
      state.messages = messages;
      $('alarm-list').innerHTML = alarms.length
        ? alarms.map((a) =>
            '<li><span class="time">' + esc(fmtTime(a.created_at)) + '</span>' +
            '<span>' + esc(a.message) + '</span></li>').join('')
        : '<li class="empty">暂无告警</li>';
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
    async command(serviceId, commandName, paras) {
      try {
        const data = await api('/api/command', {
          method: 'POST',
          body: { service_id: serviceId, command_name: commandName, paras: paras || {} },
        });
        toast('命令已下发：' + commandName + (data && data.command_id ? '（云端已受理）' : ''));
      } catch (e) { toast(e.message, true); }
    },
    setBrightness() {
      const value = Number($('brightness-range').value || 0);
      this.command('LightMonitor', 'LIGHT_SWITCH_BRIGHTNESS', { brightness: value });
    },
    async query(serviceId) {
      try {
        const data = await api('/api/query/' + serviceId, { method: 'POST' });
        toast(serviceId + ' 实时查询成功：' + JSON.stringify(data.properties));
      } catch (e) { toast(e.message, true); }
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
    retryStream(key) {
      state.streamRetry[key] = (state.streamRetry[key] || 0) + 1;
      bindStream(key, state.streams[key + '_url']);
    },
  };
  window.App = App;

  // ------------------------------------------------------------------ 启动
  $('alert-close').addEventListener('click', () => $('alert-banner').classList.add('hidden'));
  setInterval(() => {
    $('clock').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }, 1000);
  setInterval(refreshLists, 6000);

  api('/api/status').then(renderStatus).catch(() => {});
  refreshLists();
  connectWS();
})();
