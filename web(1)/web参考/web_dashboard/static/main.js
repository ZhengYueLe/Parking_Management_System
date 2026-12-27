/* ==========================================================================
   智慧停车场监控系统 · 监控大屏前端逻辑（零构建工具，原生 JS）
   --------------------------------------------------------------------------
   能力：
   - WebSocket /ws/live 实时订阅（断线自动重连）
   - REST：状态 / 命令 / 实时查询 / 白名单 / 记录 / 告警 / 时序 / 演示事件 / 代理抓拍
   - 双路 MJPEG 视频 onerror 离线占位 + 一键重试
   - ECharts 折线图（CDN 失败时降级为纯 CSS 柱状图）
   - 红色告警横幅（纯视觉提示，无浏览器语音播报）
   ========================================================================== */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const state = {
    ws: null,
    reconnectDelay: 1000,
    lastAlertId: null,
    chart: null,
    history: [],
    lotSourceToggled: false,
    streamRetry: { gate: 0, lot: 0 },
    streamTimers: { gate: null, lot: null },
  };

  // --------------------------------------------------------------- 通用工具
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
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      throw new Error('网络请求失败：' + err.message);
    }
    let json;
    try {
      json = await res.json();
    } catch (err) {
      throw new Error('接口返回非 JSON（HTTP ' + res.status + '）');
    }
    if (json.code !== 0) {
      throw new Error(json.msg || ('接口错误 code=' + json.code));
    }
    return json.data;
  }

  function fmtTime(s) {
    if (!s) return '-';
    return String(s).replace(/^\d{4}-/, '').replace(' ', ' ');
  }

  function setPill(el, text, cls) {
    if (!el) return;
    el.textContent = text;
    el.className = 'pill ' + (cls || '');
  }

  // --------------------------------------------------------------- 告警横幅
  function showAlertBanner(alert) {
    if (!alert) return;
    const banner = $('alert-banner');
    const text = $('alert-text');
    if (!banner || !text) return;
    text.textContent = '⚠ ' + (alert.message || '警告') +
      (alert.time ? '  ·  ' + fmtTime(alert.time) : '');
    banner.classList.remove('hidden');
    clearTimeout(banner.__timer);
    banner.__timer = setTimeout(() => banner.classList.add('hidden'), 9000);
  }

  // --------------------------------------------------------------- 视频流
  // MJPEG 长连接在目标不可达时，浏览器可能一直挂在 CONNECTING 不触发 onerror，
  // 大屏会长时间卡在「连接中」。因此加一道 4 秒的看门狗：超时即判离线。
  var STREAM_TIMEOUT_MS = 4000;

  function markStreamOffline(key) {
    const ph = $(key + '-placeholder');
    const tag = $(key + '-stream-state');
    if (ph) ph.classList.add('show');
    if (tag) { tag.textContent = '离线'; tag.className = 'tag tag-err'; }
  }

  function clearStreamTimer(key) {
    if (state.streamTimers[key]) {
      clearTimeout(state.streamTimers[key]);
      state.streamTimers[key] = null;
    }
  }

  function bindStream(key, url) {
    const img = $(key + '-stream');
    const ph = $(key + '-placeholder');
    const tag = $(key + '-stream-state');
    if (!img || !ph) return;
    clearStreamTimer(key);
    if (!url) {
      img.removeAttribute('src');
      ph.classList.add('show');
      if (tag) { tag.textContent = '未配置'; tag.className = 'tag tag-err'; }
      return;
    }
    if (tag) { tag.textContent = '连接中'; tag.className = 'tag'; }
    img.onerror = function () {
      clearStreamTimer(key);
      markStreamOffline(key);
    };
    img.onload = function () {
      clearStreamTimer(key);
      ph.classList.remove('show');
      if (tag) { tag.textContent = '在线'; tag.className = 'tag'; }
      state.streamRetry[key] = 0;
    };
    // 加时间戳防缓存，避免 MJPEG 断开后浏览器不重连
    img.src = url + (url.indexOf('?') >= 0 ? '&' : '?') + '_t=' + Date.now();
    state.streamTimers[key] = setTimeout(function () {
      state.streamTimers[key] = null;
      // 到点还没拿到首帧（CONNECTING 挂住 / 黑屏）→ 判离线并断开，省得占连接
      markStreamOffline(key);
      try { img.removeAttribute('src'); } catch (e) { /* 忽略 */ }
    }, STREAM_TIMEOUT_MS);
  }

  function retryStream(key) {
    const url = state.streams && state.streams[key + '_url'];
    state.streamRetry[key] = (state.streamRetry[key] || 0) + 1;
    if (state.streamRetry[key] > 5) {
      toast('已重试 5 次仍失败，请检查 Jetson 视频服务', true);
      state.streamRetry[key] = 0;
      return;
    }
    bindStream(key, url);
    toast('正在重试 ' + (key === 'gate' ? '入口' : '场内') + ' 视频…');
  }

  async function switchLotSource() {
    state.lotSourceToggled = !state.lotSourceToggled;
    try {
      await api('/api/jetson/switch_lot_source', {
        method: 'POST',
        body: { source: state.lotSourceToggled ? 'test_video' : 'camera' },
      });
      toast('已切换场内视频源：' + (state.lotSourceToggled ? '测试视频' : '实时摄像头'));
      retryStream('lot');
    } catch (err) {
      toast(err.message, true);
    }
  }

  // --------------------------------------------------------------- 状态渲染
  function renderStatus(payload) {
    if (!payload) return;
    const svc = payload.services || {};
    const light = svc.LightMonitor || {};
    const fire = svc.FireMonitor || {};
    const smoke = svc.SmokeMonitor || {};
    const veh = svc.VehicleMonitor || {};
    const env = svc.EnvParkingMonitor || {};

    // ---- 顶部 KPI
    $('kpi-free').textContent = env.freeSpots != null ? env.freeSpots : '-';
    $('kpi-total').textContent = env.totalSpots != null ? env.totalSpots : '-';
    $('kpi-temp').textContent = env.temperature != null ? env.temperature : '-';
    $('kpi-hum').textContent = env.humidity != null ? env.humidity : '-';
    const smokeText = smoke.smokeStatus == null ? '-' : (smoke.smokeStatus ? '有烟雾' : '无烟雾');
    $('kpi-smoke').textContent = smokeText;
    $('kpi-gate').textContent = veh.gateStatus || '-';

    // ---- 模式与连接
    const mode = payload.app_mode || '-';
    const badge = $('mode-badge');
    const modeText = { huawei_cloud: '华为云', gateway_direct: '网关直连', local_mock: '本地模拟' }[mode] || mode;
    badge.textContent = '模式：' + modeText;
    const conn = $('conn-badge');
    const modeInfo = payload.mode || {};
    const connected = payload.cloud_connected !== false;
    let connectionText = connected ? '● 在线' : '○ 离线';
    let connectionClass = connected ? 'badge-ok' : 'badge-off';
    if (mode === 'huawei_cloud') {
      if (!connected || modeInfo.last_error) {
        connectionText = '○ 云 API 异常';
        connectionClass = 'badge-off';
      } else if (modeInfo.device_online !== true) {
        const deviceLabel = {
          OFFLINE: '网关离线', ABNORMAL: '网关异常', INACTIVE: '网关未激活', FROZEN: '网关已冻结',
        }[modeInfo.device_status] || '网关状态未知';
        connectionText = '云 API 正常 · ' + deviceLabel;
        connectionClass = 'badge-warn';
      } else {
        connectionText = '● 网关在线';
      }
    }
    conn.textContent = connectionText;
    conn.className = 'badge ' + connectionClass;
    conn.title = modeInfo.last_error || '';

    const fb = payload.mode && payload.mode.fallback_reason;
    if (fb) {
      badge.textContent += '（已回退）';
      badge.className = 'badge badge-warn';
      badge.title = fb;
    } else {
      badge.className = 'badge';
      badge.title = '';
    }

    // ---- 演示按钮仅 local_mock 可用
    const demoGroup = $('demo-group');
    if (demoGroup) {
      demoGroup.style.opacity = mode === 'local_mock' ? '1' : '0.45';
      demoGroup.title = mode === 'local_mock' ? '' : '仅 local_mock 模式可用';
    }

    // ---- 设备状态
    const lightStatus = light.lightStatus == null ? '-' : (light.lightStatus ? '开灯' : '关灯');
    setPill($('st-light'), lightStatus, light.lightStatus ? 'on' : 'off');
    setPill($('st-lightmode'), { auto: '自动', manual: '手动' }[light.lightMode] || '-', 'pill-dim');
    $('st-ambient').textContent = light.ambientLight != null ? light.ambientLight : '-';

    const fireStatus = fire.fireStatus == null ? '-' : (fire.fireStatus ? '有火焰' : '无火焰');
    const alarmStatus = fire.alarmActive == null ? '-' : (fire.alarmActive ? '报警中' : '未报警');
    setPill($('st-fire'), fireStatus, fire.fireStatus ? 'alert' : 'off');
    setPill($('st-alarm'), alarmStatus, fire.alarmActive ? 'alert' : 'pill-dim');

    setPill($('st-smoke'), smokeText, smoke.smokeStatus ? 'alert' : 'off');

    const gate = veh.gateStatus || '-';
    setPill($('st-gate'), gate, gate === 'OPEN' ? 'on' : (gate === 'HOLD' ? 'alert' : 'off'));

    const plateEl = $('st-plate');
    const plate = veh.plateNumber || '';
    if (plate) {
      plateEl.textContent = plate;
      plateEl.className = 'plate';
    } else {
      plateEl.textContent = '暂无车牌';
      plateEl.className = 'plate empty-plate';
    }
    $('st-platetime').textContent = fmtTime(veh.eventTime);
    const regularStatus = veh.parkingRegular == null ? '-' : (veh.parkingRegular ? '合规' : '违停');
    setPill($('st-regular'), regularStatus,
      veh.parkingRegular === false ? 'alert' : 'pill-dim');

    // ---- 车位
    renderSpots(env);

    // ---- 视频流（只在首次或地址变化时重绑，避免 MJPEG 反复重启）
    if (payload.streams && !state.streams) {
      state.streams = payload.streams;
      bindStream('gate', payload.streams.gate_url);
      bindStream('lot', payload.streams.lot_url);
    }

    // ---- 告警横幅
    if (payload.latest_alert && payload.latest_alert.id !== state.lastAlertId) {
      state.lastAlertId = payload.latest_alert.id;
      showAlertBanner(payload.latest_alert);
    }

    // ---- 日志
    if (payload.logs) renderLogs(payload.logs);
  }

  function renderSpots(env) {
    const box = $('spots');
    if (!box) return;
    if (env.totalSpots == null || env.freeSpots == null) {
      box.innerHTML = '';
      $('spots-hint').textContent = '暂无车位数据';
      return;
    }
    const total = Math.max(1, Number(env.totalSpots));
    const free = Math.max(0, Math.min(total, Number(env.freeSpots)));
    const occupied = Math.max(0, total - free);
    let html = '';
    for (let i = 0; i < total; i++) {
      const used = i < occupied;
      html += '<div class="spot ' + (used ? 'used' : 'free') + '">' +
        '<div class="spot-no">车位 ' + (i + 1) + '</div>' +
        '<div class="spot-state">' + (used ? '占用' : '空闲') + '</div></div>';
    }
    box.innerHTML = html;
    $('spots-hint').textContent = '空闲 ' + free + ' / 总计 ' + total;
  }

  function renderLogs(logs) {
    const ul = $('log-list');
    if (!ul) return;
    if (!logs || !logs.length) {
      ul.innerHTML = '<li class="empty">等待事件…</li>';
      return;
    }
    ul.innerHTML = logs.slice().reverse().slice(0, 30).map(function (l) {
      return '<li class="' + (l.level === 'warn' ? 'warn' : '') + '">' +
        '<span class="li-time">' + fmtTime(l.time) + '</span>' +
        escapeHtml(l.message) + '</li>';
    }).join('');
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  // --------------------------------------------------------------- 列表渲染
  // 列表刷新带请求序号：先发的请求如果后返回，直接丢弃，
  // 否则「新增」和「删除」连着点时，旧列表会把新列表盖回去。
  let listSeq = 0;

  async function loadWhitelist() {
    const mySeq = ++listSeq;
    try {
      const rows = await api('/api/whitelist');
      if (mySeq !== listSeq) return;
      const ul = $('wl-list');
      if (!rows || !rows.length) {
        ul.innerHTML = '<li class="empty">白名单为空</li>';
        return;
      }
      ul.innerHTML = rows.map(function (r) {
        return '<li><span><span class="li-plate">' + escapeHtml(r.plate_number) + '</span>' +
          (r.owner_name ? ' · ' + escapeHtml(r.owner_name) : '') + '</span>' +
          '<button class="btn btn-xs btn-warn" onclick="App.delWhitelist(\'' +
          escapeHtml(r.plate_number) + '\')">删除</button></li>';
      }).join('');
    } catch (err) {
      if (mySeq !== listSeq) return;
      $('wl-list').innerHTML = '<li class="empty">加载失败：' + escapeHtml(err.message) + '</li>';
    }
  }

  async function loadRecords() {
    try {
      const rows = await api('/api/records?limit=30');
      const tb = document.querySelector('#records-table tbody');
      if (!rows || !rows.length) {
        tb.innerHTML = '<tr><td colspan="6" class="empty">暂无记录</td></tr>';
        return;
      }
      tb.innerHTML = rows.map(function (r) {
        const st = r.status === 'IN'
          ? '<span class="st-in">在场</span>' : '<span class="st-out">已出场</span>';
        const fee = Number(r.fee || 0);
        return '<tr><td>' + escapeHtml(r.plate_number) + '</td><td>' + st + '</td>' +
          '<td>' + fmtTime(r.entry_time) + '</td><td>' + fmtTime(r.exit_time) + '</td>' +
          '<td>' + (r.duration_sec || 0) + 's</td>' +
          '<td class="' + (fee > 0 ? 'fee-nonzero' : '') + '">¥' + fee.toFixed(2) + '</td></tr>';
      }).join('');
    } catch (err) {
      /* 静默：记录加载失败不打断主流程 */
    }
  }

  async function loadAlarms() {
    try {
      const rows = await api('/api/alarms?limit=30');
      const ul = $('alarm-list');
      const gal = $('snapshots');
      if (!rows || !rows.length) {
        ul.innerHTML = '<li class="empty">暂无告警</li>';
        gal.innerHTML = '<p class="empty">暂无抓拍</p>';
        return;
      }
      ul.innerHTML = rows.map(function (a) {
        return '<li><span class="li-time">' + fmtTime(a.event_time) + ' · ' + a.alarm_type + '</span>' +
          escapeHtml(a.message) +
          (a.plate_number ? ' <span class="li-plate">' + escapeHtml(a.plate_number) + '</span>' : '') +
          '</li>';
      }).join('');

      const snaps = rows.filter(function (a) { return a.snapshot; });
      if (!snaps.length) {
        gal.innerHTML = '<p class="empty">暂无抓拍</p>';
      } else {
        gal.innerHTML = snaps.map(function (a) {
          const url = '/api/proxy/snapshot/' + encodeURIComponent(a.snapshot);
          return '<figure><img src="' + url + '" alt="违停抓拍" ' +
            'onerror="this.parentNode.innerHTML=\'<figcaption>图片加载失败</figcaption>\'" />' +
            '<figcaption>' + escapeHtml(a.plate_number || '-') + ' · ' + fmtTime(a.event_time) + '</figcaption></figure>';
        }).join('');
      }
    } catch (err) {
      /* 静默 */
    }
  }

  // --------------------------------------------------------------- 图表
  function renderChart(points) {
    state.history = points || [];
    if (window.__ECHARTS_FAILED || typeof window.echarts === 'undefined') {
      renderChartFallback();
      return;
    }
    const box = $('chart');
    if (!box) return;
    if (!state.chart) {
      state.chart = window.echarts.init(box);
      window.addEventListener('resize', function () { state.chart && state.chart.resize(); });
    }
    $('chart-fallback').classList.add('hidden');
    box.classList.remove('hidden');

    const times = state.history.map(function (p) { return (p.created_at || '').slice(11); });
    state.chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: { textStyle: { color: '#8fa3c8' }, top: 0 },
      grid: { left: 42, right: 42, top: 34, bottom: 28 },
      xAxis: { type: 'category', data: times, axisLabel: { color: '#8fa3c8', fontSize: 10 } },
      yAxis: [
        { type: 'value', axisLabel: { color: '#8fa3c8', fontSize: 10 }, splitLine: { lineStyle: { color: 'rgba(120,160,255,0.12)' } } },
        { type: 'value', axisLabel: { color: '#8fa3c8', fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        { name: '温度℃', type: 'line', smooth: true, data: state.history.map(function (p) { return p.temperature; }), itemStyle: { color: '#22d3ee' }, lineStyle: { width: 2 } },
        { name: '湿度%', type: 'line', smooth: true, data: state.history.map(function (p) { return p.humidity; }), itemStyle: { color: '#34d399' }, lineStyle: { width: 2 } },
        { name: '光照ADC', type: 'line', smooth: true, yAxisIndex: 1, data: state.history.map(function (p) { return p.ambient_light; }), itemStyle: { color: '#fbbf24' }, lineStyle: { width: 2 } },
      ],
    });
  }

  function renderChartFallback() {
    const fb = $('chart-fallback');
    const box = $('chart');
    if (!fb) return;
    box.classList.add('hidden');
    fb.classList.remove('hidden');
    const last = state.history[state.history.length - 1];
    if (!last) {
      fb.innerHTML = '<p class="empty">等待时序数据…（ECharts CDN 不可用，已降级为数值面板）</p>';
      return;
    }
    const rows = [
      ['温度', last.temperature, 50, '℃'],
      ['湿度', last.humidity, 100, '%'],
      ['光照', last.ambient_light, 4095, ''],
    ];
    fb.innerHTML = rows.map(function (r) {
      const pct = Math.max(0, Math.min(100, (Number(r[1]) || 0) / r[2] * 100));
      return '<div class="fb-row"><span>' + r[0] + '</span>' +
        '<div class="fb-bar-bg"><div class="fb-bar" style="width:' + pct.toFixed(1) + '%"></div></div>' +
        '<span class="mono">' + (r[1] != null ? r[1] : '-') + r[3] + '</span></div>';
    }).join('');
  }

  async function loadHistory() {
    try {
      const rows = await api('/api/history?limit=30');
      renderChart(rows);
    } catch (err) {
      renderChartFallback();
    }
  }

  // --------------------------------------------------------------- 交互动作
  async function command(serviceId, commandName, paras) {
    try {
      const data = await api('/api/command', {
        method: 'POST',
        body: { service_id: serviceId, command_name: commandName, paras: paras || {} },
      });
      toast((data && data.command_id ? '华为云已受理：' : '命令已下发：') + commandName);
      setTimeout(refreshAll, 400);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function query(serviceId) {
    try {
      const data = await api('/api/query/' + encodeURIComponent(serviceId), { method: 'POST' });
      const props = (data && data.properties) || {};
      const text = Object.keys(props).map(function (k) { return k + '=' + props[k]; }).join(', ');
      toast('实时查询 ' + serviceId + (data && data.realtime === false ? '（缓存值）' : '') + '：' + text);
      setTimeout(refreshAll, 300);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function demo(kind, extra) {
    try {
      const data = await api('/api/demo/event', {
        method: 'POST',
        body: Object.assign({ kind: kind }, extra || {}),
      });
      const pr = data && data.plate_result;
      if (pr && pr.message) toast(pr.message);
      else toast('演示事件已注入：' + kind);
      setTimeout(refreshAll, 400);
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function addWhitelist(ev) {
    if (ev) ev.preventDefault();
    const plate = $('wl-plate').value.trim();
    const owner = $('wl-owner').value.trim();
    if (!plate) { toast('请输入车牌号', true); return false; }
    try {
      await api('/api/whitelist', { method: 'POST', body: { plate_number: plate, owner_name: owner, note: '' } });
      $('wl-plate').value = '';
      $('wl-owner').value = '';
      toast('已添加白名单：' + plate);
      loadWhitelist();
    } catch (err) {
      toast(err.message, true);
    }
    return false;
  }

  async function delWhitelist(plate) {
    try {
      await api('/api/whitelist/' + encodeURIComponent(plate), { method: 'DELETE' });
      toast('已删除白名单：' + plate);
      loadWhitelist();
    } catch (err) {
      toast(err.message, true);
    }
  }

  // --------------------------------------------------------------- WebSocket
  function connectWS() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = proto + '//' + location.host + '/ws/live';
    let ws;
    try {
      ws = new WebSocket(url);
    } catch (err) {
      scheduleReconnect();
      return;
    }
    state.ws = ws;

    ws.onopen = function () {
      state.reconnectDelay = 1000;
    };
    ws.onmessage = function (ev) {
      let payload;
      try { payload = JSON.parse(ev.data); } catch (e) { return; }
      renderStatus(payload);
      if (payload.latest_alert) loadAlarms();
    };
    ws.onerror = function () { /* 交给 onclose 处理 */ };
    ws.onclose = function () {
      $('conn-badge').textContent = '○ 断线重连中';
      $('conn-badge').className = 'badge badge-off';
      scheduleReconnect();
    };
  }

  function scheduleReconnect() {
    setTimeout(function () {
      connectWS();
    }, state.reconnectDelay);
    state.reconnectDelay = Math.min(state.reconnectDelay * 1.6, 10000);
  }

  // --------------------------------------------------------------- 轮询兜底
  async function refreshAll() {
    try {
      const payload = await api('/api/status');
      renderStatus(payload);
    } catch (err) { /* 忽略 */ }
    loadWhitelist();
    loadRecords();
    loadAlarms();
    loadHistory();
  }

  // --------------------------------------------------------------- 时钟
  function tickClock() {
    const d = new Date();
    const p = function (n) { return (n < 10 ? '0' : '') + n; };
    $('clock').textContent = p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  // --------------------------------------------------------------- 启动
  function init() {
    $('alert-close').addEventListener('click', function () {
      $('alert-banner').classList.add('hidden');
    });

    tickClock();
    setInterval(tickClock, 1000);
    connectWS();
    refreshAll();
    setInterval(function () { loadRecords(); loadHistory(); }, 5000);
  }

  // 暴露给 onclick 使用
  window.App = {
    command: command,
    query: query,
    demo: demo,
    addWhitelist: addWhitelist,
    delWhitelist: delWhitelist,
    retryStream: retryStream,
    switchLotSource: switchLotSource,
    refreshAll: refreshAll,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
