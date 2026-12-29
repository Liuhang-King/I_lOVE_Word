/* ============================================================
   《我爱背单词》v1 P0 浏览器端应用
   纯原生 ES6+，零第三方依赖；覆盖契约 #1~#17 全部接口。
   ============================================================ */
(function () {
  'use strict';

  // -------------------------------------------------------------------------
  // 常量与错误码中文映射（依据 v1/docs/00-P0契约.md）
  // -------------------------------------------------------------------------
  const TOKEN_KEY = 'iloveword_token';
  const USER_KEY = 'iloveword_user';
  const IMPORT_MAX_BYTES = 10 * 1024 * 1024;
  const IMPORT_FORMATS = ['txt', 'csv'];
  const MASTERY_STATUS = { 0: '未学习', 1: '复习中', 2: '已掌握' };
  const QUESTION_LABELS = {
    0: '混合题型',
    1: '中文选英文（单选）',
    2: '中文选英文（多选）',
    3: '英文选中文（单选）',
    4: '英文选中文（多选）',
    5: '连词成句'
  };
  const DIRECTION_LABELS = { auto: '自动识别', en2zh: '英文查中文', zh2en: '中文查英文' };
  const ERROR_MESSAGES = {
    1001: '参数错误，请检查输入内容',
    1002: '用户名已存在，请更换用户名',
    2001: '登录已过期，请重新登录',
    2002: '无权限执行此操作（公共词本只读或无权访问该资源）',
    3001: '请求的资源不存在',
    3002: '词本或单词已存在，发生冲突',
    4001: '文件格式或解析错误（仅支持 .txt / .csv，单文件不超过 10MB）',
    5000: '服务内部错误，请稍后重试'
  };

  const VIEW_META = {
    books: { kicker: '词本管理', title: '案头词卷', desc: '公共词本可随时翻阅，个人词本用来收纳并导入你自己的词表。', mark: '壹' },
    query: { kicker: '单词查询', title: '翻检词条', desc: '按英文或中文查找，连「大概表示」一并呈现。', mark: '贰' },
    study: { kicker: '背单词', title: '灯下词卡', desc: '一题一卡，借形象化提示把词义记进心里。', mark: '叁' }
  };

  // API 地址：URL 参数 ?api= 优先，其次 window.API_BASE_URL，默认同源相对路径 /api
  const urlApi = new URLSearchParams(window.location.search).get('api');
  const API_BASE = (urlApi || window.API_BASE_URL || '').replace(/\/+$/, '');

  // -------------------------------------------------------------------------
  // 全局状态
  // -------------------------------------------------------------------------
  const state = {
    token: localStorage.getItem(TOKEN_KEY) || '',
    user: readStoredUser(),
    view: 'books',
    books: [],
    booksLoading: false,
    authMode: 'login',
    query: { keyword: '', direction: 'auto', wordbooks_id: '', page: 1, page_size: 12 },
    importPage: 1,
    importPageSize: 10,
    selectedFile: null,
    importBookId: '',
    uploading: false,
    memory: { wordbooks_id: '', book_name: '', date: '', data: null },
    study: {
      setup: { wordbooks_id: '', question_type: 0, count: 10, mnemonic_mode: true },
      session: null,
      question: null,
      selected: [],
      answered: false,
      feedback: null,
      downgradeNotice: '',
      questionShownAt: 0,
      report: null,
      review_word_ids: null,
      review_label: '',
      busy: false
    },
    sentence: {
      mode: 'quiz', // quiz | sentence
      setup: { wordbooks_id: '', count: 10, mnemonic_mode: true },
      bookStats: null,
      items: [],
      index: 0,
      chosen: [],
      checked: false,
      correct: false,
      results: [],
      busy: false
    }
  };

  function readStoredUser() {
    try {
      const raw = localStorage.getItem(USER_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  // -------------------------------------------------------------------------
  // 通用工具
  // -------------------------------------------------------------------------
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function num(value, fallback) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / 1024 / 1024).toFixed(2) + ' MB';
  }

  function formatDuration(minutes) {
    const m = num(minutes, 0);
    if (m <= 0) return '0 分钟';
    if (m < 1) return m.toFixed(2) + ' 分钟（约 ' + Math.max(1, Math.round(m * 60)) + ' 秒）';
    return m.toFixed(2) + ' 分钟';
  }

  function hasChinese(text) {
    return /[\u4e00-\u9fff]/.test(String(text || ''));
  }

  function toast(message, kind) {
    const region = $('#toast-region');
    if (!region) return;
    const el = document.createElement('div');
    el.className = 'toast is-' + (kind || 'info');
    el.textContent = message;
    region.appendChild(el);
    setTimeout(function () {
      el.style.opacity = '0';
      el.style.transform = 'translateY(-6px)';
      setTimeout(function () { el.remove(); }, 220);
    }, 3600);
  }

  // -------------------------------------------------------------------------
  // 语音朗读（Web Speech API，零第三方依赖）
  // -------------------------------------------------------------------------
  const SPEECH_ICON = '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" focusable="false">' +
    '<path d="M3 9v6h4l5 5V4L7 9H3z" fill="currentColor"/>' +
    '<path d="M16 8.5c1.4 1.9 1.4 5.1 0 7M18.5 6c2.4 3.2 2.4 8.8 0 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>' +
    '</svg>';

  const SPEECH = (function () {
    const synth = window.speechSynthesis || null;
    let cachedVoice = null;
    function pickVoice() {
      if (!synth || typeof synth.getVoices !== 'function') return null;
      const voices = synth.getVoices() || [];
      if (!voices.length) return null;
      const en = voices.filter(function (v) { return /^en(-|_)/i.test(v.lang || ''); });
      const pool = en.length ? en : voices;
      cachedVoice = pool.find(function (v) {
        return /en[-_]US/i.test(v.lang || '') && /natural|google|samantha|aria|jenny|zira/i.test(v.name || '');
      }) || pool.find(function (v) { return /en[-_]US/i.test(v.lang || ''); })
        || pool.find(function (v) { return /en[-_]GB/i.test(v.lang || ''); })
        || pool[0];
      return cachedVoice;
    }
    if (synth && typeof synth.addEventListener === 'function') {
      synth.addEventListener('voiceschanged', pickVoice);
    }
    return {
      supported: function () { return !!(synth && window.SpeechSynthesisUtterance); },
      stop: function () {
        if (synth) { try { synth.cancel(); } catch (e) { /* 忽略 */ } }
      },
      speak: function (text, rate) {
        const content = String(text || '').trim();
        if (!content) return;
        if (!this.supported()) { toast('当前浏览器不支持语音朗读', 'error'); return; }
        try {
          synth.cancel();
          const u = new SpeechSynthesisUtterance(content);
          u.lang = 'en-US';
          u.rate = Number(rate) || 0.92;
          u.pitch = 1;
          u.volume = 1;
          const voice = cachedVoice || pickVoice();
          if (voice) u.voice = voice;
          synth.speak(u);
        } catch (e) {
          toast('语音播放失败：' + (e && e.message ? e.message : '请检查浏览器语音设置'), 'error');
        }
      }
    };
  })();

  function speakBtn(text, label) {
    const content = String(text || '').trim();
    if (!content || !SPEECH.supported()) return '';
    return '<button type="button" class="speech-btn" data-speak="' + esc(content) + '"' +
      ' title="' + esc(label || '朗读') + '" aria-label="' + esc(label || '朗读') + '">' + SPEECH_ICON + '</button>';
  }

  function replayBtn(text, label) {
    const content = String(text || '').trim();
    if (!content || !SPEECH.supported()) return '';
    return '<button type="button" class="btn btn-outline btn-sm speech-replay" data-speak="' + esc(content) + '"' +
      ' title="' + esc(label || '复播') + '" aria-label="' + esc(label || '复播') + '">' +
      SPEECH_ICON + '<span>' + esc(label || '复播句子') + '</span></button>';
  }

  document.addEventListener('click', function (e) {
    const btn = e.target && e.target.closest && e.target.closest('[data-speak]');
    if (!btn) return;
    e.stopPropagation();
    e.preventDefault();
    SPEECH.speak(btn.getAttribute('data-speak'));
  }, true);

  function skeletonCards(count) {
    let html = '<div class="grid-3">';
    for (let i = 0; i < (count || 4); i++) {
      html += '<div class="skeleton-card">' +
        '<div class="skeleton skeleton-line" style="width:55%;height:18px"></div>' +
        '<div class="skeleton skeleton-line" style="width:82%"></div>' +
        '<div class="skeleton skeleton-line last"></div></div>';
    }
    return html + '</div>';
  }

  function emptyState(glyph, title, desc, actionHtml) {
    return '<div class="empty-state">' +
      '<div class="empty-glyph" aria-hidden="true">' + esc(glyph) + '</div>' +
      '<h3>' + esc(title) + '</h3>' +
      '<p>' + esc(desc) + '</p>' +
      (actionHtml || '') +
      '</div>';
  }

  function pagerHtml(page, pageSize, total) {
    const pages = Math.max(1, Math.ceil(total / pageSize));
    if (total === 0) return '';
    return '<div class="pager">' +
      '<span>共 ' + total + ' 条 · 第 ' + page + ' / ' + pages + ' 页</span>' +
      '<div class="pager-controls">' +
      '<button type="button" class="btn btn-outline btn-sm" data-page-go="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<button type="button" class="btn btn-outline btn-sm" data-page-go="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>下一页</button>' +
      '</div></div>';
  }

  function bookOptionsHtml(selectedId, includePublic, disablePublic) {
    const books = state.books || [];
    let html = '<option value="">全部词本</option>';
    books.forEach(function (b) {
      if (b.is_system && !includePublic) return;
      const disabled = b.is_system && disablePublic ? ' disabled' : '';
      const suffix = b.is_system ? '（公共只读）' : '（' + num(b.word_count, 0) + ' 词）';
      const sel = String(selectedId) === String(b.id) ? ' selected' : '';
      html += '<option value="' + esc(b.id) + '"' + disabled + sel + '>' +
        esc(b.name) + suffix + '</option>';
    });
    return html;
  }

  // -------------------------------------------------------------------------
  // 统一 fetch 封装：Bearer token + {"code","message","data"} 解析
  // -------------------------------------------------------------------------
  class AppError extends Error {
    constructor(code, message, httpStatus) {
      super(message);
      this.code = code;
      this.httpStatus = httpStatus || 0;
    }
  }

  function handleAuthExpired(message) {
    const text = message || ERROR_MESSAGES[2001];
    clearSession();
    showAuthView(text);
    toast(text, 'error');
  }

  function clearSession() {
    state.token = '';
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    state.study.session = null;
    state.study.question = null;
    state.study.report = null;
  }

  async function request(method, path, options) {
    const opts = options || {};
    const headers = { Accept: 'application/json' };
    if (state.token) headers.Authorization = 'Bearer ' + state.token;
    let body;
    if (opts.formData) {
      body = opts.formData; // 浏览器自动设置 multipart/form-data 边界
    } else if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json; charset=utf-8';
      body = JSON.stringify(opts.body);
    }

    let response;
    try {
      response = await fetch(API_BASE + path, { method: method, headers: headers, body: body });
    } catch (err) {
      throw new AppError(5000, '无法连接后端服务，请确认服务已启动（' + (err && err.message ? err.message : '网络异常') + '）');
    }

    let payload = null;
    const raw = await response.text();
    try {
      payload = raw ? JSON.parse(raw) : null;
    } catch (e) {
      payload = null;
    }

    if (!payload || typeof payload !== 'object' || !('code' in payload)) {
      throw new AppError(5000, '服务器响应格式异常（HTTP ' + response.status + '），请稍后重试', response.status);
    }

    const code = num(payload.code, 5000);
    const serverMsg = typeof payload.message === 'string' ? payload.message.trim() : '';
    if (code !== 0) {
      const msg = serverMsg || ERROR_MESSAGES[code] || '请求失败（错误码 ' + code + '）';
      if (code === 2001 || response.status === 401) {
        handleAuthExpired(msg);
      }
      throw new AppError(code, msg, response.status);
    }
    return payload.data;
  }

  function toQuery(params) {
    const sp = new URLSearchParams();
    Object.keys(params || {}).forEach(function (k) {
      const v = params[k];
      if (v !== undefined && v !== null && v !== '') sp.set(k, String(v));
    });
    const qs = sp.toString();
    return qs ? '?' + qs : '';
  }

  // 17 个 API 的集中封装（#1 ~ #17）
  const api = {
    register: function (username, password, nickname) {
      const body = { username: username, password: password };
      if (nickname) body.nickname = nickname;
      return request('POST', '/api/auth/register', { body: body }); // #1
    },
    login: function (username, password) {
      return request('POST', '/api/auth/login', { body: { username: username, password: password } }); // #2
    },
    logout: function () {
      return request('POST', '/api/auth/logout'); // #3
    },
    me: function () {
      return request('GET', '/api/auth/me'); // #4
    },
    listWordbooks: function () {
      return request('GET', '/api/wordbooks'); // #5
    },
    createWordbook: function (name, description) {
      const body = { name: name };
      if (description) body.description = description;
      return request('POST', '/api/wordbooks', { body: body }); // #6
    },
    importWords: function (bookId, formData) {
      return request('POST', '/api/wordbooks/' + encodeURIComponent(bookId) + '/import', { formData: formData }); // #7
    },
    importLogs: function (page, pageSize) {
      return request('GET', '/api/import/logs' + toQuery({ page: page, page_size: pageSize })); // #8
    },
    queryWords: function (keyword, direction, wordbookId, page, pageSize) {
      return request('GET', '/api/words/query' + toQuery({
        keyword: keyword,
        direction: direction,
        wordbooks_id: wordbookId,
        page: page,
        page_size: pageSize
      })); // #9
    },
    createSession: function (wordbookId, questionType, count, mnemonicMode, wordIds) {
      const body = {
        wordbooks_id: Number(wordbookId),
        question_type: Number(questionType),
        count: Number(count),
        mnemonic_mode: !!mnemonicMode
      };
      if (Array.isArray(wordIds) && wordIds.length) body.word_ids = wordIds;
      return request('POST', '/api/study/sessions', { body: body }); // #10
    },
    nextQuestion: function (sessionId) {
      return request('GET', '/api/study/sessions/' + encodeURIComponent(sessionId) + '/next'); // #11
    },
    submitAnswer: function (sessionId, questionId, answer, durationMs) {
      return request('POST', '/api/study/sessions/' + encodeURIComponent(sessionId) + '/answers', {
        body: { question_id: questionId, answer: answer, duration_ms: Math.max(0, Math.round(durationMs || 0)) }
      }); // #12
    },
    finishSession: function (sessionId) {
      return request('POST', '/api/study/sessions/' + encodeURIComponent(sessionId) + '/finish'); // #13
    },
    sessionReport: function (sessionId) {
      return request('GET', '/api/study/sessions/' + encodeURIComponent(sessionId) + '/report'); // #14
    },
    memoryWords: function (wordbookId, studyDate) {
      return request('GET', '/api/memory/words' + toQuery({
        wordbooks_id: wordbookId,
        date: studyDate || undefined
      })); // #15
    },
    sentencePractice: function (wordbookId, count) {
      return request('GET', '/api/sentence/practice' + toQuery({
        wordbooks_id: wordbookId || undefined,
        count: count || undefined
      })); // #16
    },
    sentenceRecord: function (wordId, isCorrect, userAnswer, answer) {
      return request('POST', '/api/sentence/records', {
        body: {
          words_id: Number(wordId),
          is_correct: !!isCorrect,
          user_answer: userAnswer || '',
          answer: answer || ''
        }
      }); // #17
    }
  };

  // -------------------------------------------------------------------------
  // 视图切换与登录态
  // -------------------------------------------------------------------------
  function setUser(user) {
    state.user = user || null;
    if (state.user) {
      localStorage.setItem(USER_KEY, JSON.stringify(state.user));
      $('#user-name').textContent = state.user.nickname || state.user.username || '书友';
      $('#user-account').textContent = state.user.username || '';
      $('#user-avatar').textContent = (state.user.nickname || state.user.username || '词').slice(0, 1);
    }
  }

  function showAuthView(alertText) {
    $('#app-view').hidden = true;
    $('#auth-view').hidden = false;
    const alertEl = $('#auth-alert');
    if (alertText) {
      alertEl.textContent = alertText;
      alertEl.hidden = false;
    } else {
      alertEl.hidden = true;
    }
  }

  function showAppView() {
    $('#auth-view').hidden = true;
    $('#app-view').hidden = false;
  }

  function setAuthMode(mode) {
    state.authMode = mode;
    const isLogin = mode === 'login';
    $('#tab-login').classList.toggle('is-active', isLogin);
    $('#tab-login').setAttribute('aria-selected', isLogin ? 'true' : 'false');
    $('#tab-register').classList.toggle('is-active', !isLogin);
    $('#tab-register').setAttribute('aria-selected', isLogin ? 'false' : 'true');
    $('#auth-panel').setAttribute('aria-labelledby', isLogin ? 'tab-login' : 'tab-register');
    $('#auth-heading').textContent = isLogin ? '回到你的书房' : '新开一页词卷';
    $('#auth-subheading').textContent = isLogin ? '输入账号，继续今天的词卡。' : '创建账号，开始收藏属于你的词。';
    $('#nickname-field').hidden = isLogin;
    $('#auth-submit').textContent = isLogin ? '登录' : '注册并进入';
    $('#auth-demo-hint').hidden = !isLogin;
    $('#auth-password').setAttribute('autocomplete', isLogin ? 'current-password' : 'new-password');
    $('#auth-alert').hidden = true;
  }

  function navigate(view) {
    if (!VIEW_META[view]) return;
    SPEECH.stop();
    state.view = view;
    const meta = VIEW_META[view];
    $('#page-kicker').textContent = meta.kicker;
    $('#page-title').textContent = meta.title;
    $('#page-desc').textContent = meta.desc;
    $('.header-mark').textContent = meta.mark;
    $$('.nav-item').forEach(function (btn) {
      const active = btn.dataset.view === view;
      btn.classList.toggle('is-active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
    const searchForm = $('#nav-search-form');
    if (searchForm) {
      searchForm.classList.toggle('is-active', view === 'query');
      $('#nav-search-input').value = state.query.keyword || '';
    }
    renderView();
  }

  function renderView() {
    const container = $('#view-container');
    if (state.view === 'books') renderBooks(container);
    else if (state.view === 'query') renderQuery(container);
    else if (state.view === 'study') renderStudy(container);
  }

  async function loadWordbooks() {
    state.booksLoading = true;
    try {
      state.books = (await api.listWordbooks()) || [];
      // 为导入与背单词选择默认个人词本
      const personal = state.books.filter(function (b) { return !b.is_system; });
      if (!state.importBookId || !state.books.some(function (b) { return String(b.id) === String(state.importBookId) && !b.is_system; })) {
        state.importBookId = personal.length ? String(personal[0].id) : '';
      }
      if (!state.study.setup.wordbooks_id || !state.books.some(function (b) { return String(b.id) === String(state.study.setup.wordbooks_id); })) {
        const preferred = state.books.find(function (b) { return !b.is_system && num(b.word_count, 0) > 0; })
          || state.books.find(function (b) { return num(b.word_count, 0) > 0; })
          || state.books[0];
        state.study.setup.wordbooks_id = preferred ? String(preferred.id) : '';
      }
      if (!state.query.wordbooks_id && state.books.length === 1) {
        state.query.wordbooks_id = String(state.books[0].id);
      }
    } catch (err) {
      toast(err.message, 'error');
      state.books = [];
    } finally {
      state.booksLoading = false;
    }
  }

  // -------------------------------------------------------------------------
  // 视图一：词本管理（#5 GET /api/wordbooks，#6 POST /api/wordbooks）
  // -------------------------------------------------------------------------
  function renderBooks(container) {
    if (state.booksLoading) {
      container.innerHTML = '<div class="stack">' +
        '<div class="section-head"><h2 class="section-title">公共词本</h2></div>' + skeletonCards(3) +
        '<div class="section-head"><h2 class="section-title">我的词本</h2></div>' + skeletonCards(3) + '</div>';
      return;
    }

    const publicBooks = state.books.filter(function (b) { return !!b.is_system; });
    const personalBooks = state.books.filter(function (b) { return !b.is_system; });
    const totalWords = state.books.reduce(function (sum, b) { return sum + num(b.word_count, 0); }, 0);
    const totalUnlearned = state.books.reduce(function (sum, b) { return sum + num(b.unlearned_count, b.word_count); }, 0);

    function bookCardHtml(book, idx) {
      const isPublic = !!book.is_system;
      const total = num(book.word_count, 0);
      const unlearned = num(book.unlearned_count, total);
      const learned = Math.max(0, total - unlearned);
      const learnedPct = total > 0 ? Math.round(learned / total * 100) : 0;
      return '<article class="book-card' + (isPublic ? '' : ' is-personal') + '" style="--d:' + (idx * 60) + 'ms">' +
        '<div class="book-head">' +
        '<div class="book-heading"><span class="pill ' + (isPublic ? 'pill-ink' : 'pill-accent') + '">' +
        (isPublic ? '公共词本 · 只读' : '我的词本') + '</span>' +
        '<h3 class="book-name">' + esc(book.name) + '</h3></div>' +
        '<div class="book-count">' + unlearned + '<small>未学词条</small></div>' +
        '</div>' +
        '<p class="book-desc">' + esc(book.description || (isPublic ? '系统提供的共享基础词表，可直接查询与练习。' : '个人词表，支持导入词典与专项练习。')) + '</p>' +
        '<div class="book-progress" aria-label="学习进度：未学 ' + unlearned + ' 词，共 ' + total + ' 词">' +
        '<div class="book-progress-meta"><span>未学 <strong>' + unlearned + '</strong> 词</span>' +
        '<span>已学 ' + learned + ' / ' + total + '（' + learnedPct + '%）</span></div>' +
        '<div class="progress-track"><div class="progress-fill" style="width:' + learnedPct + '%"></div></div>' +
        '</div>' +
        '<div class="book-actions">' +
        '<button type="button" class="btn btn-outline btn-sm" data-book-memory="' + esc(book.id) + '" data-book-name="' + esc(book.name) + '">记忆了哪些单词</button>' +
        '<button type="button" class="btn btn-outline btn-sm" data-book-study="' + esc(book.id) + '">开始背诵</button>' +
        (isPublic
          ? '<span class="pill pill-outline">导入请先新建个人词本</span>'
          : '<button type="button" class="btn btn-ghost btn-sm" data-book-import="' + esc(book.id) + '">导入词典</button>') +
        '</div></article>';
    }

    container.innerHTML = '<div class="stack">' +
      '<section class="overview-strip reveal" style="--d:0ms" aria-label="词本概览">' +
      '<div class="overview-item"><strong>' + state.books.length + '</strong><span>词本总数</span></div>' +
      '<div class="overview-item"><strong>' + publicBooks.length + '</strong><span>公共词本</span></div>' +
      '<div class="overview-item"><strong>' + personalBooks.length + '</strong><span>我的词本</span></div>' +
      '<div class="overview-item"><strong>' + totalWords + '</strong><span>词条合计</span></div>' +
      '<div class="overview-item is-accent"><strong>' + totalUnlearned + '</strong><span>未学词条</span></div>' +
      '</section>' +

      '<section><div class="section-head"><h2 class="section-title">公共词本</h2><span class="section-note">' + publicBooks.length + ' 本 · 跨用户共享</span></div>' +
      (publicBooks.length
        ? '<div class="book-grid">' + publicBooks.map(bookCardHtml).join('') + '</div>'
        : emptyState('卷', '暂无公共词本', '系统尚未初始化公共词本。')) +
      '</section>' +

      '<section><div class="section-head"><h2 class="section-title">我的词本</h2><span class="section-note">' + personalBooks.length + ' 本</span></div>' +
      (personalBooks.length
        ? '<div class="book-grid">' + personalBooks.map(bookCardHtml).join('') + '</div>'
        : emptyState('纸', '还没有个人词本', '在下方填好名称新建一本，就能导入自己的词典了。')) +
      '</section>' +

      '<section id="create-book-section" class="card panel reveal" style="--d:60ms">' +
      '<div class="panel-head"><h2 class="section-title">新建个人词本</h2>' +
      '<span class="section-note">公共词本只读；导入词典前，请先备好一本自己的词卷。</span></div>' +
      '<form id="create-book-form" class="form-grid" novalidate>' +
      '<div class="field"><label for="new-book-name">词本名称</label>' +
      '<input id="new-book-name" class="input" type="text" maxlength="60" placeholder="例如：六级高频词" required></div>' +
      '<div class="field"><label for="new-book-desc">简介 <span class="label-optional">（选填）</span></label>' +
      '<input id="new-book-desc" class="input" type="text" maxlength="120" placeholder="写一句关于这本词表的说明"></div>' +
      '<button type="submit" class="btn btn-primary" id="create-book-btn">新建词本</button>' +
      '</form></section>' +
      renderImportPanel() + '</div>';

    $('#create-book-form').addEventListener('submit', onCreateBook);
    bindImportEvents();
  }

  async function onCreateBook(event) {
    event.preventDefault();
    const nameInput = $('#new-book-name');
    const descInput = $('#new-book-desc');
    const name = nameInput.value.trim();
    if (!name) {
      toast('请填写词本名称', 'error');
      nameInput.focus();
      return;
    }
    const btn = $('#create-book-btn');
    btn.disabled = true;
    btn.textContent = '创建中…';
    try {
      const created = await api.createWordbook(name, descInput.value.trim() || undefined);
      toast('词本「' + (created && created.name ? created.name : name) + '」已创建', 'success');
      nameInput.value = '';
      descInput.value = '';
      await loadWordbooks();
      renderBooks($('#view-container'));
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = '新建词本';
    }
  }

  function onBooksClick(event) {
    const mem = event.target.closest('[data-book-memory]');
    if (mem) {
      openMemoryModal(mem.dataset.bookMemory, mem.dataset.bookName || '');
      return;
    }
    const s = event.target.closest('[data-book-study]');
    if (s) {
      state.study.setup.wordbooks_id = s.dataset.bookStudy;
      state.study.report = null;
      navigate('study');
      return;
    }
    const imp = event.target.closest('[data-book-import]');
    if (imp) {
      state.importBookId = imp.dataset.bookImport;
      const sel = $('#import-book-select');
      if (sel) sel.value = imp.dataset.bookImport;
      const sec = $('#import-section');
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  // -------------------------------------------------------------------------
  // 按日期查看记忆过的单词（#15）
  // -------------------------------------------------------------------------
  async function openMemoryModal(bookId, bookName) {
    state.memory.wordbooks_id = bookId;
    state.memory.book_name = bookName || '';
    state.memory.date = '';
    state.memory.data = null;
    $('#memory-modal').hidden = false;
    $('#memory-modal-title').textContent = '记忆记录 · ' + (bookName || '词本');
    $('#memory-modal-sub').textContent = '按日期查看已记忆的单词';
    $('#memory-date-tabs').innerHTML = '';
    $('#memory-modal-body').innerHTML = skeletonCards(2);
    try {
      const data = await api.memoryWords(bookId);
      if (state.memory.wordbooks_id !== bookId || $('#memory-modal').hidden) return;
      state.memory.data = data;
      renderMemoryModal();
    } catch (err) {
      $('#memory-modal-body').innerHTML = emptyState('！', '加载记忆记录失败', err.message);
    }
  }

  function closeMemoryModal() {
    $('#memory-modal').hidden = true;
  }

  function renderMemoryModal() {
    const m = state.memory;
    const data = m.data || { days: [], total_records: 0 };
    const days = data.days || [];
    $('#memory-modal-sub').textContent = '共 ' + num(data.total_records, 0) + ' 次记忆 · ' + days.length + ' 天 · ' + (m.book_name || '全部词本');
    $('#memory-date-tabs').innerHTML =
      '<button type="button" class="memory-date-tab' + (!m.date ? ' is-active' : '') + '" data-memory-date="">全部日期（' + days.length + '）</button>' +
      days.map(function (d) {
        return '<button type="button" class="memory-date-tab' + (m.date === d.study_date ? ' is-active' : '') +
          '" data-memory-date="' + esc(d.study_date) + '">' + esc(d.study_date) + '（' + num(d.word_count, 0) + ' 词）</button>';
      }).join('');
    const shown = m.date ? days.filter(function (d) { return d.study_date === m.date; }) : days;
    const body = $('#memory-modal-body');
    const reviewIds = memoryReviewIds(shown);
    const reviewBar = '<div class="memory-review-bar">' +
      '<span class="section-note">按当前日期筛选，专项复习记忆过的单词</span>' +
      '<button type="button" class="btn btn-primary btn-sm" id="memory-review-btn"' + (reviewIds.length ? '' : ' disabled') + '>' +
      '复习这些词（' + reviewIds.length + ' 词）</button></div>';
    if (!shown.length) {
      body.innerHTML = reviewBar + emptyState('记', '还没有记忆记录', '开始一轮背词或连词成句后，这里会按日期记下你学过的每一个单词。');
      return;
    }
    body.innerHTML = reviewBar + shown.map(function (d) {
      return '<section class="memory-day">' +
        '<div class="memory-day-head"><span class="memory-day-date">' + esc(d.study_date) + '</span>' +
        '<span class="section-note">记忆 ' + num(d.word_count, 0) + ' 词 · 答题 ' + num(d.record_count, 0) + ' 次</span></div>' +
        '<div class="memory-word-list">' + (d.words || []).map(function (w) {
          return '<div class="memory-word-item">' +
            '<span class="memory-word-term">' + esc(w.word) + '</span>' +
            speakBtn(w.word, '朗读 ' + w.word) +
            '<span class="memory-word-trans">' + esc((w.translations || []).filter(Boolean).join('；')) + '</span>' +
            '<span class="memory-word-stat">答对 ' + num(w.correct_count, 0) + '/' + num(w.attempts, 0) + ' · ' +
            (MASTERY_STATUS[num(w.mastery_status, 0)] || '未学习') + '</span>' +
            (w.meaning_hint ? '<span class="memory-word-hint">大概表示：' + esc(w.meaning_hint) + '</span>' : '') +
            '</div>';
        }).join('') + '</div></section>';
    }).join('');
  }

  function memoryReviewIds(shownDays) {
    const ids = [];
    const seen = {};
    (shownDays || []).forEach(function (d) {
      (d.words || []).forEach(function (w) {
        const id = Number(w.words_id);
        if (id && !seen[id]) { seen[id] = true; ids.push(id); }
      });
    });
    return ids;
  }

  async function startMemoryReview() {
    const m = state.memory;
    const days = (m.data && m.data.days) || [];
    const shown = m.date ? days.filter(function (d) { return d.study_date === m.date; }) : days;
    const ids = memoryReviewIds(shown);
    if (!ids.length) { toast('当前没有可复习的记忆词', 'error'); return; }
    closeMemoryModal();
    const s = state.study;
    state.sentence.mode = 'quiz';
    s.setup.wordbooks_id = String(m.wordbooks_id);
    s.setup.count = Math.min(ids.length, 200);
    s.review_word_ids = ids.slice(0, 200);
    s.review_label = (m.date ? m.date + ' · ' : '') + (m.book_name || '词本');
    try {
      s.session = await api.createSession(m.wordbooks_id, s.setup.question_type, s.setup.count,
        s.setup.mnemonic_mode, s.review_word_ids);
      s.report = null;
      s.answered = false;
      s.feedback = null;
      s.selected = [];
      s.downgradeNotice = '';
      navigate('study');
      await loadNextQuestion();
      toast('已开始复习 ' + s.session.count + ' 个记忆词', 'success');
    } catch (err) {
      s.review_word_ids = null;
      s.review_label = '';
      toast(err.message, 'error');
    }
  }

  // -------------------------------------------------------------------------
  // 视图二：词典导入（#7 POST /api/wordbooks/{id}/import，#8 GET /api/import/logs）
  // -------------------------------------------------------------------------
  function renderImportPanel() {
    const personal = state.books.filter(function (b) { return !b.is_system; });
    const publicBooks = state.books.filter(function (b) { return !!b.is_system; });
    if (state.importBookId && !personal.some(function (b) { return String(b.id) === String(state.importBookId); })) {
      state.importBookId = personal.length ? String(personal[0].id) : '';
    }
    const notice = personal.length === 0
      ? '<div class="inline-alert is-info">公共词本只读，不能导入词条。请先在上方新建个人词本，再导入词典。 ' +
        '<button type="button" class="btn btn-outline btn-sm" data-scroll-create style="margin-left:8px">去新建词本</button></div>'
      : '';

    return '<section id="import-section" class="import-section">' +
      '<div class="section-head"><h2 class="section-title">词典导入</h2><span class="section-note">把 .txt / .csv 词表收入个人词本，逐条留下导入记录</span></div>' +
      notice +
      '<div class="step-bar" aria-label="导入步骤">' +
      '<span class="step"><span class="step-num">1</span>选定个人词本</span><span class="step-arrow" aria-hidden="true">→</span>' +
      '<span class="step"><span class="step-num">2</span>选择词表文件</span><span class="step-arrow" aria-hidden="true">→</span>' +
      '<span class="step"><span class="step-num">3</span>确认导入并查看日志</span>' +
      '</div>' +

      '<div class="import-layout">' +
      '<section class="card panel reveal" style="--d:0ms">' +
      '<div class="panel-head"><h2 class="section-title">上传词典文件</h2><span class="section-note">仅支持 .txt / .csv，单文件不超过 10MB</span></div>' +
      '<div class="field"><label for="import-book-select">导入目标词本</label>' +
      '<select id="import-book-select" class="select">' +
        personal.map(function (b) {
          return '<option value="' + esc(b.id) + '"' + (String(b.id) === String(state.importBookId) ? ' selected' : '') + '>' +
            esc(b.name) + '（' + num(b.word_count, 0) + ' 词）</option>';
        }).join('') +
        publicBooks.map(function (b) {
          return '<option value="' + esc(b.id) + '" disabled>' + esc(b.name) + '（公共只读）</option>';
        }).join('') +
      '</select></div>' +

      '<div id="dropzone" class="dropzone">' +
      '<div class="dropzone-glyph" aria-hidden="true">录</div>' +
      '<strong>拖拽词表至此，或点击选择文件</strong>' +
      '<p>支持 UTF-8 / GBK 编码的 .txt、.csv 文件</p>' +
      '<input id="import-file" type="file" accept=".txt,.csv" aria-label="选择要导入的词典文件"' + (personal.length === 0 ? ' disabled' : '') + '>' +
      '</div>' +
      '<div id="import-file-area" class="mt-4" hidden></div>' +
      '<div id="import-progress-area" class="mt-4" hidden>' +
      '<div class="progress-meta"><span id="import-progress-text">正在上传…</span><span id="import-progress-pct">0%</span></div>' +
      '<div class="progress-track mt-2"><div id="import-progress-fill" class="progress-fill"></div></div>' +
      '</div>' +
      '<div id="import-alert" class="inline-alert mt-4" role="alert" hidden></div>' +
      '<div id="import-result" class="mt-4" hidden></div>' +
      '</section>' +

      '<aside class="guide-card reveal" style="--d:60ms">' +
      '<h3>词表格式备忘</h3>' +
      '<ul>' +
      '<li>公共词本只读，导入须先新建个人词本。</li>' +
      '<li><code>CSV</code> 需含 9 列表头，末列为「大概表示」。</li>' +
      '<li><code>TXT</code> 每行以制表符分隔 6 段。</li>' +
      '<li>单文件上限 10MB，支持 UTF-8 / GBK 编码。</li>' +
      '</ul></aside></div>' +

      '<div class="section-head"><h2 class="section-title">导入日志</h2><span class="section-note">按时间倒序记录每一次誊录</span></div>' +
      '<div id="import-logs-area">' + skeletonCards(2) + '</div></section>';
  }

  function bindImportEvents() {
    $('#import-book-select').addEventListener('change', function (e) {
      state.importBookId = e.target.value;
    });
    $('#import-file').addEventListener('change', function (e) {
      if (e.target.files && e.target.files[0]) handleSelectedFile(e.target.files[0]);
    });
    const dz = $('#dropzone');
    dz.addEventListener('dragover', function (e) { e.preventDefault(); dz.classList.add('is-dragover'); });
    dz.addEventListener('dragleave', function () { dz.classList.remove('is-dragover'); });
    dz.addEventListener('drop', function (e) {
      e.preventDefault();
      dz.classList.remove('is-dragover');
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        handleSelectedFile(e.dataTransfer.files[0]);
      }
    });
    loadImportLogs();
  }

  function onImportClick(event) {
    if (event.target.closest('[data-scroll-create]')) {
      const form = $('#create-book-form');
      if (form) form.scrollIntoView({ behavior: 'smooth', block: 'center' });
      const input = $('#new-book-name');
      if (input) input.focus();
      return;
    }
    const goto = event.target.closest('[data-goto]');
    if (goto) { navigate(goto.dataset.goto); return; }
    const p = event.target.closest('[data-log-page]');
    if (p) {
      state.importPage = num(p.dataset.logPage, 1);
      loadImportLogs();
      return;
    }
    if (event.target.closest('#import-start-btn')) startImport();
    if (event.target.closest('#import-cancel-btn')) {
      state.selectedFile = null;
      $('#import-file').value = '';
      $('#import-file-area').hidden = true;
      $('#import-result').hidden = true;
      $('#import-alert').hidden = true;
    }
  }

  function showImportAlert(text, isInfo) {
    const el = $('#import-alert');
    if (!el) return;
    el.textContent = text;
    el.classList.toggle('is-info', !!isInfo);
    el.hidden = !text;
  }

  function handleSelectedFile(file) {
    const alert = $('#import-alert');
    if (alert) alert.hidden = true;
    const result = $('#import-result');
    if (result) result.hidden = true;
    const ext = (file.name.split('.').pop() || '').toLowerCase();
    if (IMPORT_FORMATS.indexOf(ext) === -1) {
      showImportAlert('文件格式不支持（当前为 .' + (ext || '无后缀') + '）：仅支持 .txt / .csv 格式的词典文件。');
      toast('仅支持 .txt / .csv 文件', 'error');
      state.selectedFile = null;
      $('#import-file-area').hidden = true;
      return;
    }
    if (file.size > IMPORT_MAX_BYTES) {
      showImportAlert('文件超过 10MB 上限（当前 ' + formatBytes(file.size) + '），请拆分或压缩后再导入。');
      toast('文件超过 10MB 上限', 'error');
      state.selectedFile = null;
      $('#import-file-area').hidden = true;
      return;
    }
    if (!state.importBookId) {
      showImportAlert('请先新建个人词本，再导入词典。', true);
      return;
    }
    state.selectedFile = file;
    const area = $('#import-file-area');
    area.hidden = false;
    area.innerHTML = '<div class="file-chip"><strong>' + esc(file.name) + '</strong>' +
      '<span>' + formatBytes(file.size) + '</span>' +
      '<div class="row"><button type="button" id="import-start-btn" class="btn btn-primary btn-sm">开始导入</button>' +
      '<button type="button" id="import-cancel-btn" class="btn btn-ghost btn-sm">取消</button></div></div>';
  }

  async function startImport() {
    const file = state.selectedFile;
    const bookId = state.importBookId;
    if (!file || !bookId || state.uploading) return;
    if (file.size > IMPORT_MAX_BYTES) {
      showImportAlert('文件超过 10MB 上限，无法导入。');
      return;
    }
    state.uploading = true;
    const startBtn = $('#import-start-btn');
    if (startBtn) { startBtn.disabled = true; startBtn.textContent = '导入中…'; }
    const cancelBtn = $('#import-cancel-btn');
    if (cancelBtn) cancelBtn.disabled = true;
    const fileInput = $('#import-file');
    if (fileInput) fileInput.disabled = true;

    const progressArea = $('#import-progress-area');
    const fill = $('#import-progress-fill');
    const pct = $('#import-progress-pct');
    const text = $('#import-progress-text');
    progressArea.hidden = false;
    fill.classList.remove('is-error');
    let progress = 6;
    fill.style.width = progress + '%';
    pct.textContent = progress + '%';
    text.textContent = '正在上传「' + file.name + '」…';
    // fetch 无原生上传进度事件，用分段推进呈现上传/解析状态，响应到达后收尾
    const timer = setInterval(function () {
      if (progress < 82) progress = Math.min(82, progress + 7);
      fill.style.width = progress + '%';
      pct.textContent = progress + '%';
    }, 220);

    const formData = new FormData();
    formData.append('file', file, file.name);
    try {
      const result = await api.importWords(bookId, formData);
      clearInterval(timer);
      progress = 100;
      fill.style.width = '100%';
      pct.textContent = '100%';
      text.textContent = '上传与解析完成';
      showImportAlert('');
      const resultBox = $('#import-result');
      resultBox.hidden = false;
      resultBox.innerHTML = '<div class="inline-alert is-info" style="margin-bottom:0">' +
        '导入完成：共 ' + num(result.total_rows, 0) + ' 行，成功 ' + num(result.success_rows, 0) +
        ' 条，失败 ' + num(result.failed_rows, 0) + ' 条。' +
        (result.error_detail ? '<br><span class="error-detail">' + esc(result.error_detail) + '</span>' : '') +
        '</div>';
      toast('词典导入完成，成功 ' + num(result.success_rows, 0) + ' 条', 'success');
      state.selectedFile = null;
      if (fileInput) { fileInput.value = ''; }
      $('#import-file-area').hidden = true;
      await loadWordbooks();
      state.importPage = 1;
      await loadImportLogs();
    } catch (err) {
      clearInterval(timer);
      fill.classList.add('is-error');
      text.textContent = '导入失败';
      showImportAlert(err.message);
      toast(err.message, 'error');
    } finally {
      state.uploading = false;
      if (startBtn) { startBtn.disabled = false; startBtn.textContent = '开始导入'; }
      if (cancelBtn) cancelBtn.disabled = false;
      if (fileInput && personalExists()) fileInput.disabled = false;
    }
  }

  function personalExists() {
    return state.books.some(function (b) { return !b.is_system; });
  }

  async function loadImportLogs() {
    const area = $('#import-logs-area');
    if (!area) return;
    area.innerHTML = skeletonCards(2);
    try {
      const data = await api.importLogs(state.importPage, state.importPageSize);
      const items = (data && data.items) || [];
      const total = num(data && data.total, 0);
      if (!items.length) {
        area.innerHTML = emptyState('录', '暂无导入日志', '上传第一份词典后，这里会记录每次导入的结果。');
        return;
      }
      let html = '<div class="table-wrap"><table class="data-table"><thead><tr>' +
        '<th>文件</th><th>格式</th><th>总行数</th><th>成功</th><th>失败</th><th>状态</th><th>说明</th><th>导入时间</th>' +
        '</tr></thead><tbody>';
      items.forEach(function (row) {
        const ok = row.status === 'success';
        html += '<tr>' +
          '<td><strong>' + esc(row.file_name) + '</strong></td>' +
          '<td>' + esc(String(row.file_format || '').toUpperCase()) + '</td>' +
          '<td class="num">' + num(row.total_rows, 0) + '</td>' +
          '<td class="num">' + num(row.success_rows, 0) + '</td>' +
          '<td class="num">' + num(row.failed_rows, 0) + '</td>' +
          '<td><span class="pill ' + (ok ? 'pill-success' : 'pill-danger') + '">' + (ok ? '成功' : '部分失败') + '</span></td>' +
          '<td>' + (row.error_detail ? '<span class="error-detail">' + esc(row.error_detail) + '</span>' : '<span style="color:var(--text-faint)">—</span>') + '</td>' +
          '<td class="num">' + esc(row.created_at) + '</td>' +
          '</tr>';
      });
      html += '</tbody></table></div>' + pagerHtml(num(data.page, state.importPage), state.importPageSize, total);
      area.innerHTML = html;
    } catch (err) {
      area.innerHTML = emptyState('！', '日志加载失败', err.message);
    }
  }

  // -------------------------------------------------------------------------
  // 视图三：单词查询（#9 GET /api/words/query）
  // -------------------------------------------------------------------------
  function renderQuery(container) {
    const q = state.query;
    container.innerHTML = '<section class="card query-bar reveal" style="--d:0ms">' +
      '<form id="query-form" class="query-grid" novalidate>' +
      '<div class="field" style="margin:0"><label for="query-keyword">关键词</label>' +
      '<input id="query-keyword" class="input" type="search" placeholder="输入英文单词或中文释义" value="' + esc(q.keyword) + '"></div>' +
      '<div class="field" style="margin:0"><span class="field-label">查询方向</span>' +
      '<div class="segmented" role="group" aria-label="查询方向">' +
      ['auto', 'en2zh', 'zh2en'].map(function (d) {
        return '<button type="button" data-direction="' + d + '" class="' + (q.direction === d ? 'is-active' : '') + '" aria-pressed="' + (q.direction === d ? 'true' : 'false') + '">' + DIRECTION_LABELS[d] + '</button>';
      }).join('') + '</div></div>' +
      '<div class="field" style="margin:0"><label for="query-book">词本筛选</label>' +
      '<select id="query-book" class="select">' + bookOptionsHtml(q.wordbooks_id, true, false) + '</select></div>' +
      '<button type="submit" class="btn btn-primary">查找</button>' +
      '</form></section>' +
      '<div id="query-results" class="mt-6">' + skeletonCards(2) + '</div>';

    $('#query-form').addEventListener('submit', function (e) {
      e.preventDefault();
      q.keyword = $('#query-keyword').value.trim();
      q.wordbooks_id = $('#query-book').value;
      q.page = 1;
      const navInput = $('#nav-search-input');
      if (navInput) navInput.value = q.keyword;
      runQuery();
    });
    $('#query-book').addEventListener('change', function (e) {
      q.wordbooks_id = e.target.value;
      q.page = 1;
      if (q.keyword) runQuery();
    });
    $$('[data-direction]', container).forEach(function (btn) {
      btn.addEventListener('click', function () {
        q.direction = btn.dataset.direction;
        $$('[data-direction]', container).forEach(function (b) {
          const active = b === btn;
          b.classList.toggle('is-active', active);
          b.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
        q.page = 1;
        if (q.keyword) runQuery();
      });
    });
    if (q.keyword) runQuery();
    else {
      $('#query-results').innerHTML = emptyState('检', '输入关键词开始查找', '可以查英文单词，也可以按中文释义反查；结果会附带形象化的「大概表示」。');
    }
  }

  function onQueryClick(event) {
    const btn = event.target.closest('[data-query-page]');
    if (btn) {
      state.query.page = num(btn.dataset.queryPage, 1);
      runQuery();
    }
  }

  async function runQuery() {
    const area = $('#query-results');
    if (!area) return;
    const q = state.query;
    area.innerHTML = skeletonCards(2);
    try {
      const data = await api.queryWords(q.keyword, q.direction, q.wordbooks_id, q.page, q.page_size);
      const items = (data && data.items) || [];
      const total = num(data && data.total, 0);
      if (!items.length) {
        area.innerHTML = emptyState('无', '没有找到匹配的词条', '换个关键词，或把词本筛选切到「全部词本」再试试。');
        return;
      }
      let html = '<div class="section-head">' +
        '<h2 class="section-title">查询结果</h2>' +
        '<span class="section-note">共找到 ' + total + ' 条 · ' + esc(DIRECTION_LABELS[q.direction] || q.direction) + '</span></div>' +
        '<div class="word-grid">';
      items.forEach(function (item, idx) {
        const translations = Array.isArray(item.translations) ? item.translations : [];
        const mastery = MASTERY_STATUS[num(item.mastery_status, 0)] || '未学习';
        const masteryClass = num(item.mastery_status, 0) === 2 ? 'pill-success'
          : num(item.mastery_status, 0) === 1 ? 'pill-ink' : 'pill-outline';
        html += '<article class="word-card" style="--d:' + (idx * 45) + 'ms">' +
          '<div class="word-top">' +
          '<h3 class="word-term">' + esc(item.word) + '</h3>' +
          speakBtn(item.word, '朗读 ' + item.word) +
          '<span class="word-phonetic">' + esc(item.phonetic || '') + '</span>' +
          '</div>' +
          '<div class="word-translations">' +
          (item.part_of_speech ? '<span class="pill pill-ink">' + esc(item.part_of_speech) + '</span>' : '') +
          translations.filter(Boolean).map(function (t) { return '<span class="pill">' + esc(t) + '</span>'; }).join('') +
          '</div>' +
          (item.meaning_hint
            ? '<div class="hint-box"><span class="hint-label">大概表示：</span>' + esc(item.meaning_hint) + '</div>'
            : '') +
          (item.example ? '<p class="word-example">' + esc(item.example) + '</p>' : '') +
          '<div class="word-meta">' +
          '<span class="pill ' + masteryClass + '">' + mastery + '</span>' +
          '<span class="pill pill-outline">难度 Lv.' + num(item.difficulty_level, 1) + '</span>' +
          '</div></article>';
      });
      html += '</div>' + pagerHtml(num(data.page, q.page), q.page_size, total);
      area.innerHTML = html;
    } catch (err) {
      area.innerHTML = emptyState('！', '查询失败', err.message);
      toast(err.message, 'error');
    }
  }

  // -------------------------------------------------------------------------
  // 视图四：背单词（#10 ~ #14）
  // -------------------------------------------------------------------------
  function renderStudy(container) {
    if (state.sentence.mode === 'sentence') {
      renderSentenceView(container);
      return;
    }
    if (state.study.report) {
      renderReport(container, state.study.report);
      return;
    }
    if (state.study.session && state.study.question) {
      renderQuestion(container);
      return;
    }
    renderStudySetup(container);
  }

  function studyModeBar() {
    const isSentence = state.sentence.mode === 'sentence';
    return '<div class="mode-tabs reveal" role="tablist" aria-label="练习模式">' +
      '<button type="button" class="mode-tab' + (isSentence ? '' : ' is-active') + '" data-study-mode="quiz" role="tab"' +
      (isSentence ? '' : ' aria-selected="true"') + '>常规背词</button>' +
      '<button type="button" class="mode-tab' + (isSentence ? ' is-active' : '') + '" data-study-mode="sentence" role="tab"' +
      (isSentence ? ' aria-selected="true"' : '') + '>连词成句</button>' +
      '</div>';
  }

  function renderStudySetup(container) {
    const s = state.study.setup;
    const books = state.books.filter(function (b) { return num(b.word_count, 0) > 0; });
    container.innerHTML = '<div class="stack">' + studyModeBar() +
      '<section class="card setup-card reveal" style="--d:0ms">' +
      '<div class="panel-head"><h2 class="section-title">布置一轮练习</h2>' +
      '<span class="section-note">多选题在素材不足时会自动降级为单选题，并给出提示</span></div>' +
      '<form id="study-setup-form" class="setup-grid" novalidate>' +
      '<div class="field"><label for="study-book">选择词本</label>' +
      '<select id="study-book" class="select">' +
      (books.length
        ? books.map(function (b) {
          return '<option value="' + esc(b.id) + '"' + (String(b.id) === String(s.wordbooks_id) ? ' selected' : '') + '>' +
            esc(b.name) + '（' + num(b.word_count, 0) + ' 词' + (b.is_system ? '，公共' : '') + '）</option>';
        }).join('')
        : '<option value="">暂无可用词本</option>') +
      '</select></div>' +
      '<div class="field"><label for="study-type">题型</label>' +
      '<select id="study-type" class="select">' +
      Object.keys(QUESTION_LABELS).map(function (k) {
        return '<option value="' + k + '"' + (num(s.question_type, 0) === Number(k) ? ' selected' : '') + '>' + QUESTION_LABELS[k] + '</option>';
      }).join('') +
      '</select></div>' +
      '<div class="field"><label for="study-count">题量</label>' +
      '<input id="study-count" class="input" type="number" min="1" max="200" value="' + num(s.count, 10) + '" required></div>' +
      '<div class="field" style="margin:0"><label for="study-mnemonic">助记模式</label>' +
      '<label class="check-line"><input id="study-mnemonic" type="checkbox"' + (s.mnemonic_mode ? ' checked' : '') + '>' +
      '<span>题干显示「大概表示」（默认开启，可关闭以保证测试严肃性）</span></label></div>' +
      '<button type="submit" class="btn btn-primary" id="study-start-btn">开始背单词</button>' +
      '</form></section>' +
      '<div class="setup-guide reveal" style="--d:60ms">' +
      '<div class="setup-guide-item"><strong>选词本</strong><span>公共词本与个人词本均可出题，题量最多 200 题。</span></div>' +
      '<div class="setup-guide-item"><strong>助记模式</strong><span>默认在题干与反馈附「大概表示」，适合自学；可取消勾选以关闭提示，保证测试严肃性。</span></div>' +
      '<div class="setup-guide-item"><strong>动态难度</strong><span>按连续正确次数调整难度，答错自动回退一级。</span></div>' +
      '</div></div>';

    $('#study-setup-form').addEventListener('submit', onStartStudy);
  }

  // -------------------------------------------------------------------------
  // 练习模式二：连词成句（#16）
  // -------------------------------------------------------------------------

  async function ensureSentenceStats() {
    const st = state.sentence;
    if (st.bookStats !== null || st.statsLoading) return;
    st.statsLoading = true;
    try {
      const data = await api.sentencePractice('', 1);
      st.bookStats = data.book_stats || [];
    } catch (e) {
      st.bookStats = [];
    } finally {
      st.statsLoading = false;
    }
    if (state.view === 'study' && st.mode === 'sentence') renderView();
  }

  function renderSentenceView(container) {
    const st = state.sentence;
    if (!st.items.length) {
      renderSentenceSetup(container);
      return;
    }
    if (st.results.length >= st.items.length) {
      renderSentenceResult(container);
      return;
    }
    renderSentenceQuiz(container);
  }

  function renderSentenceSetup(container) {
    const st = state.sentence;
    const stats = st.bookStats || [];
    const options = state.books.filter(function (b) {
      return stats.some(function (s) { return String(s.wordbooks_id) === String(b.id); });
    });
    if (!st.setup.wordbooks_id || !options.some(function (b) { return String(b.id) === String(st.setup.wordbooks_id); })) {
      st.setup.wordbooks_id = options.length ? String(options[0].id) : '';
    }
    const curStat = stats.find(function (s) { return String(s.wordbooks_id) === String(st.setup.wordbooks_id); });
    const maxCount = curStat ? curStat.count : 0;
    if (curStat && st.setup.count > curStat.count) st.setup.count = curStat.count;

    container.innerHTML = '<div class="stack">' + studyModeBar() +
      '<section class="card setup-card reveal" style="--d:0ms">' +
      '<div class="panel-head"><h2 class="section-title">连词成句 · 布置练习</h2>' +
      '<span class="section-note">把打乱的单词依次点选，拼回完整英文句子</span></div>' +
      '<form id="sentence-setup-form" class="setup-grid" novalidate>' +
      '<div class="field"><label for="sentence-book">选择词本</label>' +
      '<select id="sentence-book" class="select">' +
      (options.length
        ? options.map(function (b) {
          const s = stats.find(function (x) { return String(x.wordbooks_id) === String(b.id); });
          return '<option value="' + esc(b.id) + '"' + (String(b.id) === String(st.setup.wordbooks_id) ? ' selected' : '') + '>' +
            esc(b.name) + '（' + num(s ? s.count : 0, 0) + ' 句例句）</option>';
        }).join('')
        : '<option value="">暂无带例句的词本</option>') +
      '</select></div>' +
      '<div class="field"><label for="sentence-count">题量</label>' +
      '<input id="sentence-count" class="input" type="number" min="1" max="' + Math.max(1, maxCount) + '" value="' + num(st.setup.count, 10) + '" required></div>' +
      '<div class="field" style="margin:0"><label for="sentence-mnemonic">词义提示</label>' +
      '<label class="check-line"><input id="sentence-mnemonic" type="checkbox"' + (st.setup.mnemonic_mode ? ' checked' : '') + '>' +
      '<span>显示目标词「大概表示」，帮助理解句意</span></label></div>' +
      '<button type="submit" class="btn btn-primary" id="sentence-start-btn"' + (options.length ? '' : ' disabled') + '>开始连词成句</button>' +
      '</form></section>' +
      '<div class="setup-guide reveal" style="--d:60ms">' +
      '<div class="setup-guide-item"><strong>怎么练</strong><span>每题给出一个目标词与词义，下方词块已打乱，按顺序点选拼成原句；点已选词块可撤回。</span></div>' +
      '<div class="setup-guide-item"><strong>例句范围</strong><span>当前共 ' + num(stats.reduce(function (a, b) { return a + b.count; }, 0), 0) + ' 条带例句词条；其余词条尚未补例句，暂不参与本练习。</span></div>' +
      '<div class="setup-guide-item"><strong>学习记录</strong><span>每句提交后，目标词立即计入「记忆了哪些单词」与词本已学进度，并可在记忆记录里一键复习。</span></div>' +
      '</div></div>';

    $('#sentence-setup-form').addEventListener('submit', onStartSentence);
    $('#sentence-book').addEventListener('change', function (e) {
      st.setup.wordbooks_id = e.target.value;
      renderView();
    });
    if (st.bookStats === null) ensureSentenceStats();
  }

  async function onStartSentence(event) {
    event.preventDefault();
    const st = state.sentence;
    const count = Number($('#sentence-count').value);
    st.setup.wordbooks_id = $('#sentence-book').value;
    st.setup.mnemonic_mode = !!$('#sentence-mnemonic').checked;
    if (!st.setup.wordbooks_id) { toast('暂无带例句的词本', 'error'); return; }
    if (!Number.isInteger(count) || count < 1) { toast('题量须为正整数', 'error'); return; }
    const btn = $('#sentence-start-btn');
    btn.disabled = true;
    btn.textContent = '正在铺句…';
    try {
      const data = await api.sentencePractice(st.setup.wordbooks_id, count);
      st.bookStats = data.book_stats || st.bookStats;
      st.items = data.items || [];
      st.index = 0;
      st.chosen = [];
      st.checked = false;
      st.correct = false;
      st.results = [];
      if (!st.items.length) { toast('该词本暂无可用例句', 'error'); return; }
      renderView();
    } catch (e) {
      toast(e.message || '加载连词成句失败', 'error');
      btn.disabled = false;
      btn.textContent = '开始连词成句';
    }
  }

  function sentenceChosenTexts(item) {
    return state.sentence.chosen.map(function (i) { return item.tokens[i]; });
  }

  function renderSentenceQuiz(container) {
    const st = state.sentence;
    const item = st.items[st.index];
    const chosen = st.chosen;
    const chosenSet = {};
    chosen.forEach(function (i) { chosenSet[i] = true; });
    const userText = sentenceChosenTexts(item).join(' ');
    const answerText = item.answer_tokens.join(' ');
    const correct = userText === answerText;
    const firstDiff = item.answer_tokens.findIndex(function (t, i) {
      return sentenceChosenTexts(item)[i] !== t;
    });

    const chosenHtml = chosen.length
      ? chosen.map(function (i, pos) {
        let cls = 'sentence-chip is-picked';
        if (st.checked) {
          const ok = item.tokens[i] === item.answer_tokens[pos];
          cls += ok ? ' is-right' : ' is-wrong';
        }
        return '<button type="button" class="' + cls + '" data-sentence-remove="' + i + '"' + (st.checked ? ' disabled' : '') + '>' +
          esc(item.tokens[i]) + '</button>';
      }).join('')
      : '<span class="sentence-empty">依次点击下方词块，拼回完整英文句子</span>';

    const poolHtml = item.tokens.map(function (tok, i) {
      return chosenSet[i]
        ? '<span class="sentence-chip is-used" aria-hidden="true">' + esc(tok) + '</span>'
        : '<button type="button" class="sentence-chip" data-sentence-token="' + i + '">' + esc(tok) + '</button>';
    }).join('');

    container.innerHTML = '<div class="stack">' + studyModeBar() +
      '<div class="quiz-layout">' +
      '<section class="card quiz-card reveal" style="--d:0ms">' +
      '<div class="quiz-head"><span class="pill pill-ink">连词成句</span>' +
      '<span class="quiz-step">第 ' + (st.index + 1) + ' / ' + st.items.length + ' 句</span></div>' +
      '<div class="sentence-target">' +
      '<div class="sentence-word">' + esc(item.word) + ' ' + speakBtn(item.word, '朗读 ' + item.word) + '</div>' +
      '<div class="sentence-meaning">' + esc((item.translations || []).join('；') || '（暂无释义）') + '</div>' +
      (st.setup.mnemonic_mode && item.meaning_hint
        ? '<div class="quiz-hint"><span class="hint-label">大概表示：</span>' + esc(item.meaning_hint) + '</div>'
        : '') +
      '</div>' +
      '<div class="sentence-area-label">你的句子</div>' +
      '<div class="sentence-answer" aria-label="已选词块">' + chosenHtml + '</div>' +
      '<div class="sentence-area-label">打乱的词块</div>' +
      '<div class="sentence-pool" aria-label="可选词块">' + poolHtml + '</div>' +
      '<div class="sentence-actions">' +
      (st.checked
        ? '<button type="button" class="btn btn-primary" id="sentence-next-btn">' +
          (st.index + 1 >= st.items.length ? '查看成绩' : '下一句') + '</button>'
        : '<button type="button" class="btn btn-primary" id="sentence-submit-btn"' + (chosen.length ? '' : ' disabled') + '>提交句子</button>' +
          '<button type="button" class="btn btn-outline" id="sentence-hint-btn">提示下一词</button>' +
          '<button type="button" class="btn btn-ghost" id="sentence-reset-btn"' + (chosen.length ? '' : ' disabled') + '>重置</button>') +
      '</div>' +
      (st.checked
        ? '<div class="inline-alert ' + (correct ? 'is-success' : 'is-error') + ' sentence-feedback">' +
          '<strong>' + (correct ? '拼句正确' : '词序有误') + '</strong>' +
          '<p>正确句子：<span class="sentence-answer-text">' + esc(answerText) + '</span></p>' +
          (correct ? '' : '<p>你的拼接：' + esc(userText || '（未填）') + '</p>') +
          '<div class="sentence-replay">' + replayBtn(item.example, '复播句子') + '</div>' +
          '<p class="sentence-feedback-note">' + esc(item.word) + '：' + esc((item.translations || []).join('；')) +
          (item.meaning_hint ? ' · 大概表示：' + esc(item.meaning_hint) : '') + '</p>' +
          '</div>'
        : '') +
      '</section>' +
      '<aside class="quiz-aside" aria-label="练习信息">' +
      '<div class="card aside-card"><h3>本轮进度</h3>' +
      '<div class="aside-stat"><span>已完成</span><strong>' + st.results.length + ' / ' + st.items.length + '</strong></div>' +
      '<div class="aside-stat"><span>答对</span><strong>' + st.results.filter(function (r) { return r.correct; }).length + '</strong></div>' +
      '<div class="aside-stat"><span>当前词块</span><strong>' + chosen.length + ' / ' + item.tokens.length + '</strong></div>' +
      '</div>' +
      '<div class="card aside-card"><div class="aside-glyph" aria-hidden="true">句</div>' +
      '<h3>练习小笺</h3><p class="aside-note">结合目标词词义与句子结构排列词块；点已选词块可撤回，卡住时用「提示下一词」补上正确词。</p>' +
      '</div></aside></div></div>';
  }

  async function onSentenceClick(event) {
    const st = state.sentence;
    if (st.busy) return;
    const t = event.target;

    const mode = t.closest('[data-study-mode]');
    if (mode) {
      SPEECH.stop();
      st.mode = mode.dataset.studyMode;
      if (st.mode === 'sentence') ensureSentenceStats();
      renderView();
      return;
    }
    if (!st.items.length) return;
    if (st.checked) {
      if (t.closest('#sentence-next-btn')) {
        SPEECH.stop();
        st.index += 1;
        st.chosen = [];
        st.checked = false;
        st.correct = false;
        renderView();
      }
      return;
    }
    const token = t.closest('[data-sentence-token]');
    if (token) {
      const idx = Number(token.dataset.sentenceToken);
      if (st.chosen.indexOf(idx) === -1) {
        st.chosen.push(idx);
        renderView();
      }
      return;
    }
    const rem = t.closest('[data-sentence-remove]');
    if (rem) {
      const idx = Number(rem.dataset.sentenceRemove);
      const pos = st.chosen.indexOf(idx);
      if (pos !== -1) {
        st.chosen.splice(pos, 1);
        renderView();
      }
      return;
    }
    if (t.closest('#sentence-reset-btn')) {
      st.chosen = [];
      renderView();
      return;
    }
    if (t.closest('#sentence-hint-btn')) {
      const item = st.items[st.index];
      const texts = sentenceChosenTexts(item);
      const pos = item.answer_tokens.findIndex(function (x, i) { return texts[i] !== x; });
      const need = pos === -1 ? (texts.length < item.answer_tokens.length ? item.answer_tokens[texts.length] : '') : item.answer_tokens[pos];
      if (need) {
        if (pos !== -1) st.chosen = st.chosen.slice(0, pos);
        const pick = item.tokens.findIndex(function (tok, i) {
          return tok === need && st.chosen.indexOf(i) === -1;
        });
        if (pick !== -1) {
          st.chosen.push(pick);
          toast('已补上第 ' + (st.chosen.length) + ' 个正确词', 'info');
        }
        renderView();
      }
      return;
    }
    if (t.closest('#sentence-submit-btn') && st.chosen.length) {
      const item = st.items[st.index];
      const userText = sentenceChosenTexts(item).join(' ');
      st.correct = userText === item.answer_tokens.join(' ');
      st.busy = true;
      try {
        await api.sentenceRecord(item.words_id, st.correct, userText, item.example); // #17
        st.checked = true;
        st.results.push({
          word: item.word,
          correct: st.correct,
          example: item.example,
          user_answer: userText
        });
        renderView();
        SPEECH.speak(item.example); // 无论对错，提交后自动朗读完整原句
      } catch (err) {
        toast('学习记录保存失败：' + err.message, 'error');
      } finally {
        st.busy = false;
      }
    }
  }

  function renderSentenceResult(container) {
    const st = state.sentence;
    const total = st.results.length;
    const right = st.results.filter(function (r) { return r.correct; }).length;
    const pct = total ? Math.round(right / total * 100) : 0;
    container.innerHTML = '<div class="stack">' + studyModeBar() +
      '<section class="report-hero reveal" style="--d:0ms">' +
      '<p class="report-kicker">连词成句 · 本轮成绩</p>' +
      '<h2>' + (pct >= 80 ? '句法渐熟，落笔有章' : (pct >= 50 ? '再练几轮，语序自顺' : '慢慢来，先记词再串句')) + '</h2>' +
      '<div class="report-metrics">' +
      '<div class="metric"><strong>' + total + '</strong><span>完成句数</span></div>' +
      '<div class="metric"><strong>' + right + '</strong><span>拼对句数</span></div>' +
      '<div class="metric"><strong>' + (total - right) + '</strong><span>待巩固</span></div>' +
      '<div class="metric"><strong>' + pct + '%</strong><span>正确率</span></div>' +
      '</div></section>' +
      '<section class="card panel reveal" style="--d:60ms">' +
      '<div class="panel-head"><h2 class="section-title">逐句回顾</h2><span class="section-note">' + total + ' 句</span></div>' +
      '<div class="sentence-review">' +
      st.results.map(function (r, i) {
        return '<div class="sentence-review-item">' +
          '<div class="sentence-review-head"><span class="pill ' + (r.correct ? 'pill-ink' : 'pill-accent') + '">' +
          (r.correct ? '正确' : '待巩固') + '</span><strong>' + esc(r.word) + '</strong>' +
          speakBtn(r.word, '朗读 ' + r.word) +
          '<span class="sentence-review-idx">第 ' + (i + 1) + ' 句</span></div>' +
          '<p class="sentence-review-text">' + esc(r.example) + '</p>' +
          (r.correct ? '' : '<p class="sentence-review-wrong">你的拼接：' + esc(r.user_answer || '（未填）') + '</p>') +
          '<div class="sentence-replay">' + replayBtn(r.example, '复播句子') + '</div>' +
          '</div>';
      }).join('') +
      '</div>' +
      '<div class="sentence-actions mt-4">' +
      '<button type="button" class="btn btn-primary" id="sentence-restart-btn">再来一轮</button>' +
      '<button type="button" class="btn btn-outline" id="sentence-back-btn">返回设置</button>' +
      '</div></section></div>';
  }

  async function onStartStudy(event) {
    event.preventDefault();
    const s = state.study;
    s.setup.wordbooks_id = $('#study-book').value;
    s.setup.question_type = Number($('#study-type').value);
    const count = Number($('#study-count').value);
    s.setup.count = count;
    s.setup.mnemonic_mode = !!$('#study-mnemonic').checked;
    if (!s.setup.wordbooks_id) { toast('请先选择一个词本', 'error'); return; }
    if (!Number.isInteger(count) || count < 1 || count > 200) {
      toast('题量须为 1 到 200 之间的整数', 'error');
      return;
    }
    const btn = $('#study-start-btn');
    btn.disabled = true;
    btn.textContent = '正在铺卡…';
    try {
      s.session = await api.createSession(s.setup.wordbooks_id, s.setup.question_type, count, s.setup.mnemonic_mode);
      s.report = null;
      s.review_word_ids = null;
      s.review_label = '';
      s.answered = false;
      s.feedback = null;
      s.selected = [];
      s.downgradeNotice = '';
      await loadNextQuestion();
    } catch (err) {
      toast(err.message, 'error');
      btn.disabled = false;
      btn.textContent = '开始背单词';
    }
  }

  async function loadNextQuestion() {
    const s = state.study;
    if (!s.session) return;
    const sessionId = s.session.study_sessions_id;
    try {
      const data = await api.nextQuestion(sessionId);
      if (data && data.finished) {
        await finishAndReport();
        return;
      }
      const q = data && data.question;
      if (!q) {
        await finishAndReport();
        return;
      }
      // 题型降级提示（多选题素材不足时后端会降级为对应单选）
      const wanted = num(s.setup.question_type, 0);
      const actual = num(q.question_type, 0);
      if (wanted !== 0 && actual !== wanted) {
        s.downgradeNotice = '当前词本的同义组或多释义素材不足，已将「' + QUESTION_LABELS[wanted] +
          '」自动降级为「' + QUESTION_LABELS[actual] + '」。';
      } else {
        s.downgradeNotice = '';
      }
      s.question = q;
      s.selected = [];
      s.answered = false;
      s.feedback = null;
      s.questionShownAt = performance.now();
      renderView();
    } catch (err) {
      toast(err.message, 'error');
      s.session = null;
      s.question = null;
      renderView();
    }
  }

  function renderQuestion(container) {
    const s = state.study;
    const q = s.question;
    const answeredCount = num(s.session.total_questions, 0);
    const target = num(s.session.count, num(s.setup.count, 10));
    const currentNo = s.answered ? answeredCount : answeredCount + 1;
    const pct = target > 0 ? Math.min(100, Math.round(answeredCount / target * 100)) : 0;
    const isZhPrompt = hasChinese(q.prompt);
    const isMulti = !!q.multi_select;

    let html = '<div class="quiz-layout reveal" style="--d:0ms"><div class="quiz-shell">' +
      '<div class="quiz-status">' +
      '<div class="quiz-progress"><div class="progress-meta" style="margin-bottom:6px">' +
      '<span>第 ' + currentNo + ' / ' + target + ' 题</span><span>' + pct + '%</span></div>' +
      '<div class="progress-track"><div class="progress-fill" style="width:' + pct + '%"></div></div></div>' +
      '<div class="quiz-stats">' +
      '<span class="pill pill-ink">难度 Lv.' + num(q.difficulty_level, 1) + '</span>' +
      '<span class="pill pill-outline">' + (isMulti ? '多选' : '单选') + '</span>' +
      '</div></div>';

    if (s.downgradeNotice) {
      html += '<div class="inline-alert is-info" role="status">' + esc(s.downgradeNotice) + '</div>';
    }

    html += '<div class="quiz-card">' +
      '<div class="quiz-eyebrow">' +
      '<span class="pill pill-accent">' + esc(QUESTION_LABELS[q.question_type] || ('题型 ' + q.question_type)) + '</span>' +
      '<span class="section-note">本词 ' + num(q.score, 0) + ' 分</span>' +
      (q.word ? '<span class="quiz-speak">' + replayBtn(q.word, '朗读单词') + '</span>' : '') +
      '</div>' +
      '<h2 class="quiz-prompt' + (isZhPrompt ? ' is-zh' : '') + '">' + esc(q.prompt) + '</h2>' +
      (state.study.setup.mnemonic_mode && q.meaning_hint
        ? '<div class="quiz-hint"><span class="hint-label">大概表示：</span>' + esc(q.meaning_hint) + '</div>'
        : '') +
      '<div class="option-list" role="group" aria-label="答案选项">' +
      (q.options || []).map(function (opt) {
        const key = String(opt.key);
        const selected = s.selected.indexOf(key) !== -1;
        let cls = 'option-btn';
        if (s.answered) {
          const isCorrectKey = s.feedback && Array.isArray(s.feedback.correct_keys) && s.feedback.correct_keys.indexOf(key) !== -1;
          const isWrongPick = selected && !isCorrectKey;
          if (isCorrectKey) cls += ' is-correct';
          else if (isWrongPick) cls += ' is-wrong';
          else cls += ' is-dimmed';
        } else if (selected) {
          cls += ' is-selected';
        }
        return '<button type="button" class="' + cls + '" data-option="' + esc(key) + '"' +
          (s.answered || s.busy ? ' disabled' : '') +
          (selected && !s.answered ? ' aria-pressed="true"' : '') + '>' +
          '<span class="option-key">' + esc(key) + '</span>' +
          '<span class="option-text">' + esc(opt.text) + '</span></button>';
      }).join('') +
      '</div>';

    if (s.answered && s.feedback) {
      const fb = s.feedback;
      const correctTexts = (q.options || [])
        .filter(function (o) { return fb.correct_keys && fb.correct_keys.indexOf(String(o.key)) !== -1; })
        .map(function (o) { return o.key + '. ' + o.text; })
        .join('；');
      html += '<div class="feedback ' + (fb.is_correct ? 'is-correct' : 'is-wrong') + '" role="status" aria-live="polite">' +
        '<p class="feedback-title">' + (fb.is_correct ? '答对了，记得又牢了一点' : '差一点，看看正确答案') + '</p>' +
        '<p>正确答案：<strong>' + esc(correctTexts || '—') + '</strong></p>' +
        '<p>本题得分：<strong>+' + num(fb.score, 0) + '</strong> · 连续正确：<strong>' + num(fb.streak_correct, 0) +
        ' 次</strong> · 掌握状态：<strong>' + esc(MASTERY_STATUS[num(fb.mastery_status, 0)] || '未学习') + '</strong></p>' +
        (q.word ? '<p class="feedback-speak">目标词：<strong>' + esc(q.word) + '</strong> ' + speakBtn(q.word, '朗读 ' + q.word) + '</p>' : '') +
        (state.study.setup.mnemonic_mode && fb.meaning_hint ? '<p><span class="hint-label">大概表示：</span>' + esc(fb.meaning_hint) + '</p>' : '') +
        '</div>';
    }

    html += '<div class="quiz-action">' +
      '<button type="button" class="btn btn-ghost btn-sm" id="study-finish-early">提前结束并查看报告</button>' +
      '<div class="row">' +
      (isMulti && !s.answered
        ? '<button type="button" class="btn btn-primary" id="study-submit-btn"' + (s.selected.length === 0 || s.busy ? ' disabled' : '') + '>提交答案（已选 ' + s.selected.length + ' 项）</button>'
        : '') +
      (s.answered
        ? '<button type="button" class="btn btn-primary" id="study-next-btn"' + (s.busy ? ' disabled' : '') + '>下一题</button>'
        : '') +
      '</div></div></div></div>' +
      '<aside class="quiz-aside" aria-label="练习信息">' +
      '<div class="card aside-card">' +
      '<h3>本轮进度</h3>' +
      '<div class="aside-stat"><span>已完成</span><strong>' + answeredCount + ' / ' + target + '</strong></div>' +
      '<div class="aside-stat"><span>当前难度</span><strong>Lv.' + num(q.difficulty_level, 1) + '</strong></div>' +
      '<div class="aside-stat"><span>题型</span><strong>' + (isMulti ? '多选' : '单选') + '</strong></div>' +
      '</div>' +
      '<div class="card aside-card">' +
      '<div class="aside-glyph" aria-hidden="true">灯</div>' +
      '<h3>记忆小笺</h3>' +
      '<p class="aside-note">「大概表示」把词义放进一幅小画面里；先想画面，再核对释义，印象会更牢。</p>' +
      '</div></aside></div>';

    container.innerHTML = html;
  }

  function onViewClick(event) {
    const t = event.target;
    if (t.closest('[data-book-memory]') || t.closest('[data-book-study]') || t.closest('[data-book-import]')) {
      onBooksClick(event);
      return;
    }
    if (t.closest('[data-scroll-create]') || t.closest('[data-goto]') || t.closest('[data-log-page]') || t.closest('#import-start-btn') || t.closest('#import-cancel-btn')) {
      onImportClick(event);
      return;
    }
    if (t.closest('[data-query-page]')) {
      onQueryClick(event);
      return;
    }
    if (t.closest('[data-study-mode]') || t.closest('[data-sentence-token]') || t.closest('[data-sentence-remove]') ||
        t.closest('#sentence-submit-btn') || t.closest('#sentence-hint-btn') || t.closest('#sentence-reset-btn') ||
        t.closest('#sentence-next-btn')) {
      onSentenceClick(event);
      return;
    }
    if (t.closest('#sentence-restart-btn')) {
      SPEECH.stop();
      state.sentence.items = [];
      state.sentence.results = [];
      state.sentence.chosen = [];
      state.sentence.checked = false;
      renderView();
      return;
    }
    if (t.closest('#sentence-back-btn')) {
      SPEECH.stop();
      state.sentence.items = [];
      state.sentence.results = [];
      state.sentence.chosen = [];
      state.sentence.checked = false;
      renderView();
      return;
    }
    if (t.closest('[data-option]') || t.closest('#study-submit-btn') || t.closest('#study-next-btn') || t.closest('#study-finish-early')) {
      onQuizClick(event);
    }
  }

  async function onQuizClick(event) {
    const s = state.study;
    if (s.busy) return;
    const opt = event.target.closest('[data-option]');
    if (opt && !s.answered) {
      const key = opt.dataset.option;
      if (s.question.multi_select) {
        const idx = s.selected.indexOf(key);
        if (idx === -1) s.selected.push(key);
        else s.selected.splice(idx, 1);
        renderView();
      } else {
        s.selected = [key];
        await submitCurrentAnswer();
      }
      return;
    }
    if (event.target.closest('#study-submit-btn') && !s.answered) {
      await submitCurrentAnswer();
      return;
    }
    if (event.target.closest('#study-next-btn') && s.answered) {
      await loadNextQuestion();
      return;
    }
    if (event.target.closest('#study-finish-early')) {
      await finishAndReport();
    }
  }

  async function submitCurrentAnswer() {
    const s = state.study;
    if (!s.session || !s.question || s.answered || s.busy || s.selected.length === 0) return;
    s.busy = true;
    renderView();
    const durationMs = Math.max(0, Math.round(performance.now() - s.questionShownAt));
    try {
      const fb = await api.submitAnswer(s.session.study_sessions_id, s.question.question_id, s.selected.slice(), durationMs);
      s.feedback = fb;
      s.answered = true;
      s.session.total_questions = num(s.session.total_questions, 0) + 1;
    } catch (err) {
      toast(err.message, 'error');
      if (err.code === 1001) {
        // 题目可能已过期，自动取下一题
        await loadNextQuestion();
      }
    } finally {
      s.busy = false;
      renderView();
    }
  }

  async function finishAndReport() {
    const s = state.study;
    if (!s.session) return;
    s.busy = true;
    const sessionId = s.session.study_sessions_id;
    try {
      await api.finishSession(sessionId); // #13
      const report = await api.sessionReport(sessionId); // #14
      await loadWordbooks();
      s.report = report;
      s.session = null;
      s.question = null;
      s.feedback = null;
      s.selected = [];
      renderView();
      toast('本轮学习已完成', 'success');
    } catch (err) {
      toast(err.message, 'error');
      s.session = null;
      s.question = null;
      renderView();
    } finally {
      s.busy = false;
    }
  }

  function renderReport(container, report) {
    const records = Array.isArray(report.records) ? report.records : [];
    const accuracy = Math.round(num(report.accuracy_rate, 0) * 1000) / 10;
    const metrics = [
      ['答题数', num(report.total_questions, 0)],
      ['正确数', num(report.correct_count, 0)],
      ['正确率', accuracy + '%'],
      ['总分', num(report.total_score, 0)],
      ['用时', formatDuration(report.duration_minutes)]
    ];

    container.innerHTML = '<div class="stack">' +
      '<section class="report-hero reveal" style="--d:0ms">' +
      '<p class="report-kicker">' + (state.study.review_label ? '记忆复习 · ' + esc(state.study.review_label) + ' · SESSION #' : '学习报告 · SESSION #') + esc(report.study_sessions_id) + '</p>' +
      '<h2>这一轮，收进词卷里了</h2>' +
      '<div class="report-metrics">' +
      metrics.map(function (m) {
        return '<div class="metric"><strong>' + esc(m[1]) + '</strong><span>' + esc(m[0]) + '</span></div>';
      }).join('') +
      '</div></section>' +
      '<div class="report-body">' +
      '<div class="card aside-card report-actions">' +
      '<h3>下一步</h3>' +
      '<button type="button" class="btn btn-primary" id="report-again-btn">再来一轮</button>' +
      '<button type="button" class="btn btn-outline" id="report-books-btn">返回词本</button>' +
      '<button type="button" class="btn btn-ghost" id="report-query-btn">去查询单词</button>' +
      '</div>' +
      '<section><div class="section-head"><h2 class="section-title">逐题明细</h2>' +
      '<span class="section-note">共 ' + records.length + ' 题</span></div>' +
      (records.length
        ? '<div class="card">' + records.map(function (r, idx) {
          const userAnswer = Array.isArray(r.user_answer) ? r.user_answer.join('、') : '—';
          const correctKeys = Array.isArray(r.correct_keys) ? r.correct_keys.join('、') : '—';
          return '<div class="record-item reveal" style="--d:' + (idx * 35) + 'ms">' +
            '<div class="record-head">' +
            '<div><span class="record-word">' + esc(r.word) + '</span> ' +
            speakBtn(r.word, '朗读 ' + r.word) + ' ' +
            '<span class="pill ' + (r.is_correct ? 'pill-success' : 'pill-danger') + '">' + (r.is_correct ? '正确 +' + num(r.score, 0) : '错误 0 分') + '</span></div>' +
            '<span class="section-note">第 ' + (idx + 1) + ' 题 · ' + esc(QUESTION_LABELS[r.question_type] || ('题型 ' + r.question_type)) + ' · Lv.' + num(r.difficulty_level, 1) + '</span>' +
            '</div>' +
            '<div class="record-body">' +
            (r.translations && r.translations.filter(Boolean).length ? '<div>释义：' + esc(r.translations.filter(Boolean).join('；')) + '</div>' : '') +
            (r.meaning_hint ? '<div><span class="hint-label">大概表示：</span>' + esc(r.meaning_hint) + '</div>' : '') +
            '<div>你的作答：' + esc(userAnswer) + '　|　正确答案：' + esc(correctKeys) + '</div>' +
            '</div></div>';
        }).join('') + '</div>'
        : emptyState('卷', '本次没有答题明细', '提前结束时若尚未作答，报告会显示为空。')) +
      '</section></div></div>';

    $('#report-again-btn').addEventListener('click', async function () {
      const s = state.study;
      const ids = s.review_word_ids;
      const label = s.review_label;
      s.report = null;
      s.session = null;
      s.question = null;
      if (ids && ids.length) {
        try {
          s.session = await api.createSession(s.setup.wordbooks_id, s.setup.question_type,
            Math.min(ids.length, 200), s.setup.mnemonic_mode, ids);
          s.review_word_ids = ids;
          s.review_label = label;
          s.answered = false;
          s.feedback = null;
          s.selected = [];
          s.downgradeNotice = '';
          renderView();
          await loadNextQuestion();
        } catch (err) {
          s.review_word_ids = null;
          s.review_label = '';
          toast(err.message, 'error');
          renderView();
        }
      } else {
        renderView();
      }
    });
    $('#report-books-btn').addEventListener('click', function () { navigate('books'); });
    $('#report-query-btn').addEventListener('click', function () { navigate('query'); });
  }

  // -------------------------------------------------------------------------
  // 认证事件与启动流程
  // -------------------------------------------------------------------------
  function bindAuthEvents() {
    $('#tab-login').addEventListener('click', function () { setAuthMode('login'); });
    $('#tab-register').addEventListener('click', function () { setAuthMode('register'); });
    $('#auth-form').addEventListener('submit', onAuthSubmit);
    $('#logout-btn').addEventListener('click', onLogout);
    $$('.nav-item').forEach(function (btn) {
      btn.addEventListener('click', function () { navigate(btn.dataset.view); });
    });
    $('#nav-search-form').addEventListener('submit', function (e) {
      e.preventDefault();
      const kw = $('#nav-search-input').value.trim();
      if (!kw) {
        toast('请输入要查找的单词或中文释义', 'error');
        $('#nav-search-input').focus();
        return;
      }
      state.query.keyword = kw;
      state.query.page = 1;
      navigate('query');
    });
    $('#memory-modal').addEventListener('click', function (e) {
      if (e.target.closest('[data-memory-close]')) { closeMemoryModal(); return; }
      if (e.target.closest('#memory-review-btn')) { startMemoryReview(); return; }
      const tab = e.target.closest('[data-memory-date]');
      if (tab) {
        state.memory.date = tab.dataset.memoryDate || '';
        renderMemoryModal();
      }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !$('#memory-modal').hidden) closeMemoryModal();
    });
  }

  async function onAuthSubmit(event) {
    event.preventDefault();
    const username = $('#auth-username').value.trim();
    const password = $('#auth-password').value;
    const nickname = $('#auth-nickname').value.trim();
    const alertEl = $('#auth-alert');
    alertEl.hidden = true;
    if (!username || !password) {
      alertEl.textContent = '用户名和密码不能为空';
      alertEl.hidden = false;
      return;
    }
    const btn = $('#auth-submit');
    btn.disabled = true;
    btn.textContent = state.authMode === 'login' ? '登录中…' : '注册中…';
    try {
      if (state.authMode === 'register') {
        await api.register(username, password, nickname || undefined);
        toast('注册成功，正在为你登录', 'success');
      }
      const data = await api.login(username, password);
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, state.token);
      setUser(data.user || { username: username, nickname: nickname });
      showAppView();
      await loadWordbooks();
      navigate('books');
      toast('欢迎回来，' + (state.user && state.user.nickname ? state.user.nickname : username), 'success');
    } catch (err) {
      alertEl.textContent = err.message;
      alertEl.hidden = false;
    } finally {
      btn.disabled = false;
      btn.textContent = state.authMode === 'login' ? '登录' : '注册并进入';
    }
  }

  async function onLogout() {
    try {
      await api.logout(); // #3
    } catch (err) {
      // 即使服务端退出失败，也清除本地令牌
    }
    clearSession();
    $('#auth-password').value = '';
    setAuthMode('login');
    showAuthView('');
    toast('已退出登录', 'info');
  }

  async function boot() {
    bindAuthEvents();
    $('#view-container').addEventListener('click', onViewClick);
    setAuthMode('login');
    if (!state.token) {
      showAuthView('');
      return;
    }
    showAppView();
    $('#view-container').innerHTML = skeletonCards(4);
    try {
      const me = await api.me(); // #4
      setUser(me || { username: '' });
      await loadWordbooks(); // #5
      navigate(state.view);
    } catch (err) {
      // 2001 / 401 已由 request 统一处理并退回登录态
      if (!$('#auth-view').hidden) return;
      showAuthView(err.message);
    }
  }

  boot();
})();
