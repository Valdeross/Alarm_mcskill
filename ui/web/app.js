/* McSkillTrigger — Vanilla JS (ES2020) frontend logic for Edge WebView2 & mock preview */
(function () {
  'use strict';

  var PAGE_ORDER = ['journal', 'rules', 'channels', 'detector', 'sound', 'hud', 'system'];
  var NAV_PARENT = {
    journal: 'monitoring',
    rules: 'reference',
    channels: 'triggers',
    detector: 'triggers',
    sound: 'triggers',
    hud: 'triggers',
    system: 'system'
  };

  var KIND_META = {
    PM: { label: 'ЛС', cls: 'is-pm' },
    MOD: { label: 'МОД', cls: 'is-mod' },
    RULE: { label: 'ПРАВИЛО', cls: 'is-rule' },
    TRIGGER: { label: 'ТРИГ', cls: 'is-trigger' },
    SYS: { label: 'СИСТ', cls: 'is-sys' }
  };

  var CORNER_OPTIONS = ['bottom-right', 'top-right', 'bottom-left', 'top-left'];
  var ALLOWED_DURATIONS = ['30m', '1h', '2h', '6h', '1d', '7d'];
  var RULES_PAGE_STEP = 40;
  var JOURNAL_METER_DOTS = 18;
  var SOUND_METER_DOTS = 16;
  var CD_METER_DOTS = 12;

  /* ---------------------------------------------------------------------- */
  /* State                                                                  */
  /* ---------------------------------------------------------------------- */
  var state = {
    mode: 'mock', // 'live' | 'mock'
    ready: false,
    api: null,
    appName: 'McSkillTrigger',
    appVersion: '1.0.5',
    config: {},
    invalidRegex: [],
    runtime: {
      launcher_running: false,
      java_running: false,
      java_pids: [],
      client_name: '',
      detected_nick: '',
      effective_nick: '',
      active_log_path: ''
    },
    stats: { total: 0, violations: 0 },
    history: [],
    packStatus: {},
    rulesMeta: {},
    activeCooldowns: [],
    soundPresets: [],
    paused: false,
    updateStatus: {},

    activePage: 'journal',
    journalFilter: 'all',
    journalQuery: '',
    selectedHistoryKey: null,
    selectedHistoryEntry: null,

    rulesQuery: '',
    rulesGroup: 'all',
    rulesTag: '',
    rulesLimit: RULES_PAGE_STEP,
    rulesTotal: 0,
    rulesHits: [],
    rulesProjectPolicy: [],
    rulesPrinciples: [],
    selectedRuleId: null,
    selectedRuleHit: null,
    policyExpanded: false,
    pendingRuleSelect: null,
    deleteConfirmRuleId: null,
    deleteConfirmTimer: null,

    toastTimer: null,
    saveTimer: null,
    pendingPatch: {},
    rulesSearchTimer: null,
    cooldownTickTimer: null,
    searchSeq: 0,
    copyTimers: new Map()
  };

  /* ---------------------------------------------------------------------- */
  /* DOM Helpers                                                            */
  /* ---------------------------------------------------------------------- */
  function $(id) {
    return document.getElementById(id);
  }

  function qs(sel, root) {
    return (root || document).querySelector(sel);
  }

  function qsa(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearEl(node) {
    if (!node) return;
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function setIcon(container, iconName) {
    if (!container || !window.Icons || !window.Icons[iconName]) return;
    container.innerHTML = window.Icons[iconName];
  }

  function clamp(num, lo, hi) {
    var n = Number(num);
    if (!isFinite(n)) return lo;
    return Math.max(lo, Math.min(hi, n));
  }

  function stripTrailingDot(str) {
    return String(str || '').replace(/[.!]+$/, '').trim();
  }

  function sanitizeUiText(str) {
    return String(str || '').replace(/!/g, '');
  }

  function formatMmSs(totalSec) {
    var s = Math.max(0, Math.floor(Number(totalSec) || 0));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
  }

  function buildHistoryKey(entry, index) {
    return String(entry.timestamp || '') + '|' + String(entry.kind || '') + '|' + String(entry.sender || '') + '|' + String(index);
  }

  function isViolationEntry(entry) {
    if (!entry) return false;
    if (entry.kind === 'RULE') return true;
    var codes = Array.isArray(entry.rule_codes) ? entry.rule_codes : [];
    var trigs = Array.isArray(entry.triggers) ? entry.triggers : [];
    if (!codes.length) return false;
    for (var i = 0; i < trigs.length; i++) {
      var low = String(trigs[i] || '').trim().toLowerCase();
      if (
        low.indexOf('4.1') === 0 ||
        low.indexOf('4.2') === 0 ||
        low.indexOf('4.4') === 0 ||
        low.indexOf('rmt') === 0 ||
        low.indexOf('читы') === 0 ||
        low.indexOf('дюп') === 0
      ) {
        return true;
      }
    }
    return false;
  }

  function normalizeSpans(spans, len) {
    if (!Array.isArray(spans) || !len) return [];
    var cleaned = [];
    for (var i = 0; i < spans.length; i++) {
      var pair = spans[i];
      if (!Array.isArray(pair) || pair.length < 2) continue;
      var s = clamp(Math.floor(Number(pair[0])), 0, len);
      var e = clamp(Math.floor(Number(pair[1])), 0, len);
      if (e > s) cleaned.push([s, e]);
    }
    if (!cleaned.length) return [];
    cleaned.sort(function (a, b) {
      return a[0] - b[0] || b[1] - a[1];
    });
    var merged = [cleaned[0]];
    for (var j = 1; j < cleaned.length; j++) {
      var prev = merged[merged.length - 1];
      var cur = cleaned[j];
      if (cur[0] <= prev[1]) {
        if (cur[1] > prev[1]) prev[1] = cur[1];
      } else {
        merged.push(cur);
      }
    }
    return merged;
  }

  function appendHighlighted(container, rawText, spans) {
    var text = String(rawText || '');
    var merged = normalizeSpans(spans, text.length);
    if (!merged.length) {
      container.appendChild(document.createTextNode(text));
      return;
    }
    var pos = 0;
    for (var i = 0; i < merged.length; i++) {
      var s = merged[i][0];
      var e = merged[i][1];
      if (s > pos) {
        container.appendChild(document.createTextNode(text.slice(pos, s)));
      }
      container.appendChild(el('mark', 'hl', text.slice(s, e)));
      pos = e;
    }
    if (pos < text.length) {
      container.appendChild(document.createTextNode(text.slice(pos)));
    }
  }

  /* ---------------------------------------------------------------------- */
  /* DotMatrixMeter (2. Strict Component)                                   */
  /* ---------------------------------------------------------------------- */
  function ensureDotMeter(container, count) {
    if (!container) return [];
    if (container.children.length !== count) {
      clearEl(container);
      for (var i = 0; i < count; i++) {
        container.appendChild(el('span', 'dot'));
      }
    }
    return container.children;
  }

  function updateDotMeter(container, count, filledCount, peakCount, peakFromEnd) {
    var dots = ensureDotMeter(container, count);
    var filled = clamp(Math.round(filledCount), 0, count);
    var peak = clamp(Math.round(peakCount), 0, count);
    for (var i = 0; i < dots.length; i++) {
      var dot = dots[i];
      var isFilled = false;
      var isPeak = false;
      if (peakFromEnd) {
        isFilled = i < filled;
        isPeak = isFilled && i >= count - peak;
      } else {
        isPeak = i < peak;
        isFilled = i < filled && !isPeak;
      }
      dot.classList.toggle('is-peak', isPeak);
      dot.classList.toggle('is-filled', isFilled);
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Toast & Copy Feedback                                                  */
  /* ---------------------------------------------------------------------- */
  function showToast(message, variant) {
    var node = $('toast-banner');
    if (!node) return;
    if (state.toastTimer) {
      window.clearTimeout(state.toastTimer);
      state.toastTimer = null;
    }
    node.textContent = stripTrailingDot(sanitizeUiText(message));
    node.classList.remove('hidden', 'is-ok', 'is-err');
    if (variant === 'ok') node.classList.add('is-ok');
    if (variant === 'err') node.classList.add('is-err');
    state.toastTimer = window.setTimeout(function () {
      node.classList.add('hidden');
      state.toastTimer = null;
    }, 1800);
  }

  function flashButtonLabel(btn, tempText) {
    if (!btn) return;
    var existing = state.copyTimers.get(btn);
    if (existing) {
      window.clearTimeout(existing.timer);
      btn.textContent = existing.orig;
      state.copyTimers.delete(btn);
    }
    var orig = btn.textContent;
    btn.textContent = tempText;
    btn.classList.add('is-active');
    var timer = window.setTimeout(function () {
      btn.textContent = orig;
      btn.classList.remove('is-active');
      state.copyTimers.delete(btn);
    }, 1400);
    state.copyTimers.set(btn, { orig: orig, timer: timer });
  }

  function fallbackCopyMock(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return navigator.clipboard.writeText(text).then(function () {
        return true;
      }).catch(function () {
        return legacyTextareaCopy(text);
      });
    }
    return Promise.resolve(legacyTextareaCopy(text));
  }

  function legacyTextareaCopy(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return !!ok;
    } catch (_err) {
      return false;
    }
  }

  function copyWithFeedback(text, btn, toastMsg) {
    var val = String(text || '');
    if (!val) return Promise.resolve(false);
    var p = state.mode === 'live'
      ? callApi('copy_text', [val]).then(function (res) { return !!(res && res.ok); })
      : fallbackCopyMock(val);
    return p.then(function (ok) {
      if (ok) {
        if (btn) flashButtonLabel(btn, 'Скопировано');
        showToast(toastMsg || 'Скопировано', 'ok');
      } else {
        showToast('Не удалось скопировать', 'err');
      }
      return ok;
    });
  }

  /* ---------------------------------------------------------------------- */
  /* Rich Russian Mock Backend (used when pywebview is absent)              */
  /* ---------------------------------------------------------------------- */
  function createMockData() {
    var policyItems = [
      'Нацизм, фашизм и прочие экстремистские идеологии',
      'Эротический и аморальный контекст',
      'Политический, военный и националистический контекст',
      'Дискриминация по признакам расы, цвета кожи, убеждений, пола и происхождения',
      'Призыв к суициду или упоминание групп смерти',
      'Угрозы расправы в реальной жизни',
      'Использование реальных данных игрока без его согласия',
      'Пропаганда психотропных, наркотических или никотинсодержащих веществ',
      'Нецензурная лексика и завуалированный мат',
      'Оскорбления в любой форме',
      'Реклама сторонних ресурсов, не имеющих отношения к проекту'
    ];

    var principles = [
      'При вопросах о трактовке правил обращайтесь к персоналу проекта',
      'Персонал проекта — группа добровольцев; жалобу можно подать на сайте',
      'Здравый смысл превыше любого правила'
    ];

    var rules = [
      {
        id: 'policy',
        code: 'Политика',
        group: 'policy',
        section_id: 'policy',
        section_title: 'Политика проекта',
        title: 'Общие запреты и политика общения',
        text: 'На всех площадках и серверах проекта запрещены 11 базовых категорий нарушений политики. Применяется к общему чату, ЛС, табличкам, книгам и голосовым каналам.',
        policy_ref: true,
        sanction_hint: 'От мута на 1 час до бессрочной блокировки аккаунта',
        command_templates: ['/warn {nick} п.п. политика', '/mute {nick} {duration} {code}'],
        keywords: ['политика', 'запреты', 'правила', 'мат', 'оскорбления', 'реклама'],
        slang: ['оск', 'полит', 'банворд'],
        legacy_codes: ['3.1', '3.2'],
        examples: ['Повторное нарушение увеличивает срок наказания'],
        detector_labels: ['4.2 Мат', '4.2 Оскорбление', '4.2 Политика/Розжиг'],
        server_extra: false,
        server_name: '',
        notes: 'Базовый перечень запретов проекта',
        is_custom: false
      },
      {
        id: '4.1',
        code: '4.1',
        group: 'general',
        section_id: '4',
        section_title: 'Игровой чат',
        title: 'Запрещены флуд, спам и капс',
        text: 'Запрещается повторять одинаковые сообщения чаще допустимого интервала, отправлять бессмысленные строки и злоупотреблять заглавными буквами (капс) в глобальном и локальном чате.',
        policy_ref: false,
        sanction_hint: 'Предупреждение или мут от 30 минут до 2 часов',
        command_templates: ['/tempmute {nick} {duration} п.п. {code}', '/warn {nick} п.п. {code}'],
        keywords: ['флуд', 'спам', 'капс', 'чат'],
        slang: ['caps', 'флудить', 'спамить'],
        legacy_codes: ['3.1'],
        examples: ['КУПЛЮ КВАНТОВЫЙ ШЛЕМ СРОЧНО В ЛС', 'продам продам продам 4 раза подряд'],
        detector_labels: ['4.1 Капс'],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '4.2',
        code: '4.2',
        group: 'general',
        section_id: '4',
        section_title: 'Игровой чат',
        title: 'Запрещены мат, оскорбления и нарушения политики проекта',
        text: 'Запрещается использовать нецензурную лексику, завуалированный мат, оскорбления игроков, угрозы, политический контекст и рекламу сторонних ресурсов, нарушая Политику проекта.',
        policy_ref: true,
        sanction_hint: 'Предупреждение или мут от 1 часа до 24 часов, при рецидиве бан',
        command_templates: ['/tempmute {nick} {duration} п.п. {code}', '/warn {nick} п.п. {code}'],
        keywords: ['мат', 'оскорбление', 'банворд', 'угрозы', 'реклама', 'политика', 'чат'],
        slang: ['оск', 'токсик', 'завуал'],
        legacy_codes: ['3.2'],
        examples: ['Завуалированный мат символами считается нарушением', 'Оскорбление в глобальном чате наказывается мутом'],
        detector_labels: ['4.2 Мат', '4.2 Оскорбление', '4.2 Реклама/Ссылка', '4.2 Угрозы'],
        server_extra: false,
        server_name: '',
        notes: 'Включает все 11 пунктов Политики проекта',
        is_custom: false
      },
      {
        id: '4.4',
        code: '4.4',
        group: 'general',
        section_id: '4',
        section_title: 'Игровой чат',
        title: 'Ограничение на рекламу варпов и коммерческих объявлений',
        text: 'Рекламировать один и тот же варп, магазин или услугу в глобальном чате разрешается не чаще одного раза в 10 минут. Обход через твинки или других игроков запрещён.',
        policy_ref: false,
        sanction_hint: 'Предупреждение, при повторе мут от 30 минут до 6 часов',
        command_templates: ['/tempmute {nick} {duration} п.п. {code}', '/warn {nick} п.п. {code}'],
        keywords: ['варп', 'реклама', 'магазин', 'объявление', 'кд', 'экономика'],
        slang: ['warp', 'торг', 'обмен'],
        legacy_codes: ['3.8'],
        examples: ['Повтор сообщения /warp shop через 3 минуты'],
        detector_labels: ['4.4 Варп'],
        server_extra: false,
        server_name: '',
        notes: 'Интервал настраивается в разделе Авто-детектор',
        is_custom: false
      },
      {
        id: '4.5',
        code: '4.5',
        group: 'general',
        section_id: '4',
        section_title: 'Игровой чат',
        title: 'Запрещена реклама сторонних серверов и ссылок',
        text: 'Запрещается распространять ссылки на сторонние игровые проекты, подозрительные файлы, реферальные коды и приглашения в сторонние Discord-серверы без согласования.',
        policy_ref: false,
        sanction_hint: 'Мут от 6 часов или бан до 7 дней',
        command_templates: ['/tempban {nick} {duration} п.п. {code}', '/tempmute {nick} {duration} п.п. {code}'],
        keywords: ['реклама', 'ссылка', 'дискорд', 'сервер'],
        slang: ['пиар', 'ip', 'invite'],
        legacy_codes: ['3.2'],
        examples: ['Публикация приглашения discord.gg стороннего проекта'],
        detector_labels: ['4.2 Реклама/Ссылка'],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '2.1',
        code: '2.1',
        group: 'general',
        section_id: '2',
        section_title: 'Игровые ценности',
        title: 'Запрещена торговля за реальные деньги (RMT)',
        text: 'Любые сделки с игровыми ресурсами, аккаунтами или услугами за реальную валюту, криптовалюту и переводы вне официального магазина проекта строго запрещены.',
        policy_ref: false,
        sanction_hint: 'Перманентная блокировка обеих сторон сделки',
        command_templates: ['/ban {nick} п.п. {code}'],
        keywords: ['rmt', 'реал', 'продажа', 'деньги', 'экономика'],
        slang: ['рмт', 'рубли', 'карта'],
        legacy_codes: ['1.12'],
        examples: ['Предложение продать панель за перевод на карту'],
        detector_labels: ['RMT / Реал'],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '5.1',
        code: '5.1',
        group: 'general',
        section_id: '5',
        section_title: 'Регионы и постройки',
        title: 'Запрещено гриферство и порча чужих территорий',
        text: 'Не допускается умышленное разрушение, заливание лавой или водой, кража ресурсов и создание помех в чужих регионах и поблизости от них.',
        policy_ref: false,
        sanction_hint: 'Бан от 1 дня до перманентного с откатом территории',
        command_templates: ['/tempban {nick} {duration} п.п. {code}'],
        keywords: ['гриферство', 'гриф', 'регион', 'лава', 'ловушка'],
        slang: ['гриферить', 'залив'],
        legacy_codes: ['2.4'],
        examples: ['Заливание привата лавой с высоты'],
        detector_labels: [],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '7.1',
        code: '7.1',
        group: 'general',
        section_id: '7',
        section_title: 'Несправедливые преимущества',
        title: 'Запрещены читы, макросы и эксплуатация багов',
        text: 'Запрещено использовать модификации клиента, дающие игровое преимущество, дюпать предметы и утаивать найденные уязвимости сервера от администрации.',
        policy_ref: false,
        sanction_hint: 'Блокировка аккаунта от 7 дней до перманентной',
        command_templates: ['/tempban {nick} {duration} п.п. {code}'],
        keywords: ['баги и читы', 'читы', 'дюп', 'макрос', 'уязвимость'],
        slang: ['x-ray', 'киллаура', 'dupe'],
        legacy_codes: ['2.3'],
        examples: ['Сокрытие способа дюпа предметов в механизме'],
        detector_labels: ['Читы / Дюп'],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '14.2',
        code: '14.2',
        group: 'privileges',
        section_id: '14',
        section_title: 'Привилегии',
        title: 'Корректное использование команд привилегий',
        text: 'Обладатели привилегий обязаны использовать команды телепортации и выдачи ограничений только в рамках правил, не мешая игрокам и не превышая полномочия.',
        policy_ref: false,
        sanction_hint: 'Предупреждение или временное снятие привилегии',
        command_templates: ['/warn {nick} п.п. {code}'],
        keywords: ['привилегии', 'донат', 'команды'],
        slang: ['превышение', 'злоупотребление'],
        legacy_codes: ['5.1'],
        examples: ['Телепортация к игроку без согласия ради убийства'],
        detector_labels: [],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: '20.1',
        code: '20.1',
        group: 'staff',
        section_id: '20',
        section_title: 'Обязанности модерации',
        title: 'Соблюдение нейтралитета и корректного тона',
        text: 'Персонал проекта обязан общаться уважительно, беспристрастно оценивать доказательства нарушений и указывать корректный пункт правил при выдаче наказания.',
        policy_ref: false,
        sanction_hint: 'Выговор или снятие с должности',
        command_templates: [],
        keywords: ['модер', 'персонал', 'жалобы', 'мат и оск'],
        slang: ['стафф', 'хелпер'],
        legacy_codes: [],
        examples: ['Выдача мута без указания пункта правил'],
        detector_labels: [],
        server_extra: false,
        server_name: '',
        notes: '',
        is_custom: false
      },
      {
        id: 'ht-9.2',
        code: '9.2',
        group: 'server_extra',
        section_id: '9',
        section_title: 'HiTech 1.21.1 · Доп. правила',
        title: 'Ограничение на нагрузку чанков и реакторов',
        text: 'На сервере HiTech1211 запрещается строить схемы с цикличной перегрузкой чанков, превышать лимит механизмов на регион и оставлять нестабильные реакторы без защиты.',
        policy_ref: false,
        sanction_hint: 'Предупреждение и демонтаж схемы, при повторе бан до 3 дней',
        command_templates: ['/warn {nick} п.п. {code}'],
        keywords: ['экономика', 'лаги', 'чанки', 'реактор'],
        slang: ['hitech', 'лагмашина'],
        legacy_codes: ['2.17'],
        examples: ['Более 24 нагружающих механизмов в одном чанке'],
        detector_labels: [],
        server_extra: true,
        server_name: 'HiTech1211',
        notes: 'Дополнительное правило для HiTech1211',
        is_custom: false
      },
      {
        id: 'custom:local_note:demo',
        code: '4.2.1',
        group: 'general',
        section_id: '4',
        section_title: 'Пользовательские правила',
        title: 'Памятка по завуалированному мату в локальном чате',
        text: 'Фиксировать скриншот с полным контекстом сообщения и временем сервера перед выдачей предупреждения в спорных случаях.',
        policy_ref: false,
        sanction_hint: 'Устное предупреждение или мут 1 час',
        command_templates: ['/tempmute {nick} {duration} п.п. 4.2'],
        keywords: ['чат', 'мат', 'скриншот'],
        slang: ['локальный'],
        legacy_codes: [],
        examples: ['Сохранить полный кадр чата'],
        detector_labels: [],
        server_extra: false,
        server_name: 'HiTech1211',
        notes: 'Пользовательская заметка',
        is_custom: true
      }
    ];

    var history = [
      {
        timestamp: '21:08:12',
        kind: 'PM',
        server: 's13',
        sender: 'Kira_V',
        text: 'Подскажи, как правильно оформить заявку на перенос варпа',
        triggers: [],
        rule_codes: []
      },
      {
        timestamp: '21:09:04',
        kind: 'RULE',
        server: 's13',
        sender: 'Dron4ik',
        text: 'Опять лагает, да вы б***ь нормальный хост поставьте',
        triggers: ['4.2 Мат'],
        rule_codes: ['4.2', 'policy']
      },
      {
        timestamp: '21:10:19',
        kind: 'MOD',
        server: 's13',
        sender: 'Moder_Alex',
        text: 'Проверьте регион near spawn, игрок жаловался на залив водой',
        triggers: [],
        rule_codes: []
      },
      {
        timestamp: '21:11:02',
        kind: 'RULE',
        server: 's13',
        sender: 'NeoTrader',
        text: 'Все на /warp megashop самые низкие цены на солнечные панели',
        triggers: ['4.4 Варп megashop (3м14с < 10м)'],
        rule_codes: ['4.4']
      },
      {
        timestamp: '21:11:45',
        kind: 'TRIGGER',
        server: 's13',
        sender: 'ShadowCraft',
        text: 'Кто знает, где сейчас дежурит Valderis',
        triggers: ['Valderis'],
        rule_codes: []
      },
      {
        timestamp: '21:12:18',
        kind: 'RULE',
        server: 's13',
        sender: 'Zetex99',
        text: 'ПРОДАМ КВАНТОВЫЙ ГРАВИК СРОЧНО В ЛС',
        triggers: ['4.1 Капс'],
        rule_codes: ['4.1']
      },
      {
        timestamp: '21:12:51',
        kind: 'PM',
        server: 's13',
        sender: 'Helper_Mila',
        text: 'Выдала предупреждение игроку NeoTrader по 4.4',
        triggers: [],
        rule_codes: []
      },
      {
        timestamp: '21:13:20',
        kind: 'MOD',
        server: 's13',
        sender: 'StModer_Egor',
        text: 'Принято, спасибо за быструю реакцию по чату',
        triggers: [],
        rule_codes: []
      }
    ];

    var cooldowns = [
      { sender: 'NeoTrader', warp: 'megashop', remaining_sec: 406, cooldown_min: 10 },
      { sender: 'VoltMaster', warp: 'lux', remaining_sec: 218, cooldown_min: 10 },
      { sender: 'LinaCraft', warp: 'trade', remaining_sec: 95, cooldown_min: 10 }
    ];

    return {
      app_name: 'McSkillTrigger',
      app_version: '1.0.5',
      config: {
        mcskill_exe_path: 'C:\\Users\\John\\Desktop\\McSkill.exe',
        clients_dir: 'C:\\Users\\John\\McSkill\\clients',
        custom_log_path: '',
        only_when_java_running: true,
        pm_enabled: true,
        pm_mode: 'all',
        mod_enabled: true,
        mod_mode: 'all',
        global_local_triggers_enabled: true,
        triggers: ['Valderis', 'жалоба', 'модер', '[invalid('],
        use_regex: true,
        mcskill_rules_enabled: true,
        mcskill_caps_enabled: true,
        warp_ad_enabled: true,
        warp_ad_cooldown_min: 10,
        ignore_own_messages: true,
        player_nick: '',
        sound_enabled: true,
        sound_volume: 65,
        pm_volume: 75,
        mod_volume: 70,
        trigger_volume: 80,
        sound_cooldown_sec: 1.5,
        pm_sound_preset: 'marimba_warm',
        mod_sound_preset: 'wood_tap',
        trigger_sound_preset: 'velvet_chord',
        custom_wav_path: '',
        popup_enabled: true,
        popup_corner: 'bottom-right',
        popup_duration_sec: 6.0,
        popup_opacity: 0.94,
        popup_click_through: false,
        popup_scale: 1.0,
        popup_font_size: 9,
        minimize_to_tray: true,
        auto_update_triggers_pack: true,
        triggers_pack_url: '',
        auto_update_rules_db: true,
        rules_db_url: 'https://raw.githubusercontent.com/Valdeross/Alarm_mcskill/main/rules_db.json',
        pinned_rules: ['4.1', '4.2', '4.4'],
        collapsed_nav_groups: [],
        selected_rule_duration: '1h',
        window_width: 1040,
        window_height: 720,
        ui_theme: 'dark'
      },
      invalid_regex: ['[invalid('],
      runtime: {
        launcher_running: true,
        java_running: true,
        java_pids: [14820],
        client_name: 'HiTech1211',
        detected_nick: 'Valderis',
        effective_nick: 'Valderis',
        active_log_path: 'C:\\Users\\John\\McSkill\\clients\\HiTech1211\\logs\\latest.log'
      },
      stats: { total: 8, violations: 3 },
      history: history,
      pack_status: {
        version: '2026.12.19',
        source: 'github',
        rule_count: 11,
        pattern_count: 148,
        groups: ['4.2 Мат', '4.2 Оскорбление', '4.2 Реклама/Ссылка', '4.2 Угрозы', '4.1 Капс', '4.4 Варп', 'RMT / Реал'],
        notes: 'Базовый словарь правил McSkill',
        busy: false,
        state: 'up_to_date',
        updated: false,
        error: '',
        label: 'v2026.12.19 · 148 правил · актуален'
      },
      rules_meta: {
        version: '2026.12.19',
        source: 'bundled',
        updated_at: '2026-12-19T17:28:31Z',
        count: rules.length,
        active_client: 'HiTech1211',
        sync_busy: false,
        sync_state: 'idle',
        sync_label: 'v2026.12.19 · ' + rules.length + ' правил',
        sync_error: '',
        quick_tags: [],
        sections: [],
        servers: ['HiTech1211']
      },
      active_cooldowns: cooldowns,
      sound_presets: [
        { id: 'marimba_warm', label: 'Тёплая маримба' },
        { id: 'wood_tap', label: 'Тихий стук по дереву' },
        { id: 'water_drop', label: 'Капля воды' },
        { id: 'velvet_chord', label: 'Бархатный аккорд' },
        { id: 'glass_dew', label: 'Стеклянная роса' },
        { id: 'breath_pulse', label: 'Ночной импульс' },
        { id: 'custom', label: 'Свой .wav файл' },
        { id: 'none', label: 'Без звука' }
      ],
      paused: false,
      update_status: {
        state: 'idle',
        current_version: '1.0.5',
        latest_version: '1.0.5',
        has_update: false,
        label: 'Версия 1.0.5 · актуальна',
        btn_text: 'Проверить обновления',
        progress: 0,
        error: ''
      },
      _mockRules: rules,
      _mockPolicy: policyItems,
      _mockPrinciples: principles
    };
  }

  var mockStore = null;

  function findSpansJS(text, needles) {
    var src = String(text || '').toLowerCase().replace(/ё/g, 'е');
    var spans = [];
    for (var i = 0; i < needles.length; i++) {
      var n = needles[i];
      if (!n || n.length < 2) continue;
      var idx = 0;
      while ((idx = src.indexOf(n, idx)) !== -1) {
        spans.push([idx, idx + n.length]);
        idx += n.length;
      }
    }
    return normalizeSpans(spans, src.length);
  }

  function validateMockRegexList(triggers, useRegex) {
    if (!useRegex || !Array.isArray(triggers)) return [];
    var bad = [];
    for (var i = 0; i < triggers.length; i++) {
      var t = String(triggers[i] || '').trim();
      if (!t) continue;
      try {
        new RegExp(t, 'i');
      } catch (_err) {
        bad.push(t);
      }
    }
    return bad;
  }

  function mockSearchRules(params) {
    var qRaw = String((params && params.query) || '').trim();
    var q = qRaw.toLowerCase().replace(/ё/g, 'е').replace(/п\.п\.?/g, ' ').replace(/\s+/g, ' ').trim();
    var group = String((params && params.group) || 'all').toLowerCase();
    var tag = String((params && params.tag) || '').toLowerCase().replace(/ё/g, 'е').trim();
    var limit = clamp(Number((params && params.limit) || RULES_PAGE_STEP), 1, 500);
    var pinned = new Set(state.config.pinned_rules || []);
    var tokens = q ? q.split(' ').filter(Boolean) : [];
    var hits = [];

    for (var i = 0; i < mockStore._mockRules.length; i++) {
      var r = mockStore._mockRules[i];
      if (group === 'favorites') {
        if (!pinned.has(r.id) && !pinned.has(r.code)) continue;
      } else if (group !== 'all' && r.group !== group) {
        continue;
      }
      if (tag) {
        var tagBlob = (
          r.title + ' ' + r.section_title + ' ' + r.text + ' ' +
          (r.keywords || []).join(' ') + ' ' + (r.slang || []).join(' ')
        ).toLowerCase().replace(/ё/g, 'е');
        var tagHit = tagBlob.indexOf(tag) !== -1;
        if (tag === 'чат' && r.section_id === '4') tagHit = true;
        if (tag === 'мат и оск' && (r.code === '4.2' || r.id === 'policy')) tagHit = true;
        if (tag === 'варп' && r.code === '4.4') tagHit = true;
        if (tag === 'экономика' && (r.code === '4.4' || r.code === '2.1' || r.section_id === '9')) tagHit = true;
        if (tag === 'гриферство' && r.code === '5.1') tagHit = true;
        if (tag === 'баги и читы' && r.code === '7.1') tagHit = true;
        if (tag === 'реклама' && (r.code === '4.2' || r.code === '4.4' || r.code === '4.5' || r.id === 'policy')) tagHit = true;
        if (!tagHit) continue;
      }

      var score = 0;
      var legacyMatched = '';
      var reason = '';

      if (!tokens.length) {
        score = r.server_extra ? 15 : 1;
        if (r.server_extra && r.server_name) reason = 'Сервер ' + r.server_name;
      } else {
        var codeLow = String(r.code || '').toLowerCase();
        var idLow = String(r.id || '').toLowerCase();
        var legacyArr = (r.legacy_codes || []).map(function (c) { return String(c).toLowerCase(); });
        var titleLow = String(r.title || '').toLowerCase().replace(/ё/g, 'е');
        var textLow = String(r.text || '').toLowerCase().replace(/ё/g, 'е');
        var kwLow = (r.keywords || []).join(' ').toLowerCase().replace(/ё/g, 'е');
        var slangLow = (r.slang || []).join(' ').toLowerCase().replace(/ё/g, 'е');

        for (var k = 0; k < tokens.length; k++) {
          var tok = tokens[k];
          if (codeLow === tok || idLow === tok) {
            score += 1000;
            reason = 'Точный пункт ' + r.code;
          } else if (legacyArr.indexOf(tok) !== -1) {
            score += 350;
            legacyMatched = tok;
            reason = 'Старый п. ' + tok + ' → ' + r.code;
          } else if (codeLow.indexOf(tok) === 0 && /^\d/.test(tok)) {
            score += 400;
            reason = 'Подпункт ' + r.code;
          } else if (titleLow.indexOf(tok) !== -1 || kwLow.indexOf(tok) !== -1) {
            score += 120;
            if (!reason) reason = 'Заголовок/тег';
          } else if (slangLow.indexOf(tok) !== -1) {
            score += 90;
            if (!reason) reason = 'Синоним';
          } else if (textLow.indexOf(tok) !== -1) {
            score += 50;
            if (!reason) reason = 'Текст пункта';
          }
        }
        if (score <= 0) continue;
      }

      hits.push({
        rule: r,
        score: score,
        match_reason: reason,
        legacy_matched: legacyMatched,
        title_spans: tokens.length ? findSpansJS(r.title, tokens) : [],
        text_spans: tokens.length ? findSpansJS(r.text, tokens) : []
      });
    }

    hits.sort(function (a, b) {
      return b.score - a.score;
    });

    return {
      total: hits.length,
      version: mockStore.rules_meta.version,
      active_client: mockStore.runtime.client_name,
      hits: hits.slice(0, limit),
      project_policy: mockStore._mockPolicy.slice(),
      principles: mockStore._mockPrinciples.slice(),
      sections: [],
      quick_tags: []
    };
  }

  /* ---------------------------------------------------------------------- */
  /* RPC Adapter                                                            */
  /* ---------------------------------------------------------------------- */
  function callApi(method, args) {
    var list = Array.isArray(args) ? args : [];
    if (state.mode === 'live' && state.api && typeof state.api[method] === 'function') {
      try {
        return Promise.resolve(state.api[method].apply(state.api, list));
      } catch (err) {
        console.error('RPC error:', method, err);
        return Promise.resolve({ ok: false, error: String(err) });
      }
    }
    return callMock(method, list);
  }

  function callMock(method, args) {
    if (!mockStore) mockStore = createMockData();
    switch (method) {
      case 'mark_ready':
        return Promise.resolve({ ok: true });
      case 'get_bootstrap':
        return Promise.resolve({
          app_name: mockStore.app_name,
          app_version: mockStore.app_version,
          config: Object.assign({}, mockStore.config),
          invalid_regex: validateMockRegexList(mockStore.config.triggers, mockStore.config.use_regex),
          runtime: Object.assign({}, mockStore.runtime),
          stats: Object.assign({}, mockStore.stats),
          history: mockStore.history.slice(),
          pack_status: Object.assign({}, mockStore.pack_status),
          rules_meta: Object.assign({}, mockStore.rules_meta),
          active_cooldowns: mockStore.active_cooldowns.map(function (c) { return Object.assign({}, c); }),
          sound_presets: mockStore.sound_presets.slice(),
          paused: mockStore.paused,
          update_status: Object.assign({}, mockStore.update_status)
        });
      case 'save_config': {
        var patch = args[0] || {};
        Object.assign(mockStore.config, patch);
        mockStore.invalid_regex = validateMockRegexList(mockStore.config.triggers, mockStore.config.use_regex);
        return Promise.resolve({
          ok: true,
          config: Object.assign({}, mockStore.config),
          invalid_regex: mockStore.invalid_regex.slice()
        });
      }
      case 'toggle_pause':
        mockStore.paused = !mockStore.paused;
        handlePushEvent({ type: 'paused', paused: mockStore.paused });
        return Promise.resolve({ paused: mockStore.paused });
      case 'trigger_test_alert': {
        var now = new Date();
        var ts = [now.getHours(), now.getMinutes(), now.getSeconds()].map(function (n) {
          return String(n).padStart(2, '0');
        }).join(':');
        var entry = {
          timestamp: ts,
          kind: 'PM',
          server: 's13',
          sender: 'andre28',
          text: 'Тестовое входящее ЛС — звук мягкой маримбы и мини-окно',
          triggers: ['Тест'],
          rule_codes: []
        };
        mockStore.history.push(entry);
        mockStore.stats.total += 1;
        handlePushEvent({ type: 'history_entry', entry: entry, stats: Object.assign({}, mockStore.stats) });
        return Promise.resolve({ ok: true, entry: entry, stats: Object.assign({}, mockStore.stats) });
      }
      case 'clear_history':
        mockStore.history = [];
        mockStore.stats = { total: 0, violations: 0 };
        handlePushEvent({ type: 'history_cleared', stats: { total: 0, violations: 0 } });
        return Promise.resolve({ ok: true, stats: { total: 0, violations: 0 } });
      case 'search_rules':
        return Promise.resolve(mockSearchRules(args[0] || {}));
      case 'get_rule': {
        var target = String(args[0] || '').toLowerCase();
        var found = mockStore._mockRules.find(function (r) {
          return r.id.toLowerCase() === target || r.code.toLowerCase() === target;
        }) || null;
        return Promise.resolve({
          rule: found,
          detector_active: found ? isDetectorActiveForRule(found) : false,
          project_policy: mockStore._mockPolicy.slice(),
          principles: mockStore._mockPrinciples.slice()
        });
      }
      case 'toggle_pin_rule': {
        var rid = String(args[0] || '');
        var cur = Array.isArray(mockStore.config.pinned_rules) ? mockStore.config.pinned_rules.slice() : [];
        var idx = cur.indexOf(rid);
        if (idx >= 0) cur.splice(idx, 1);
        else cur.push(rid);
        mockStore.config.pinned_rules = cur;
        return Promise.resolve({ pinned_rules: cur });
      }
      case 'add_custom_rule': {
        var payload = Object.assign({}, args[0] || {});
        if (!payload.code) return Promise.resolve({ ok: false, error: 'Укажите код правила' });
        payload.id = 'custom:' + payload.code.toLowerCase().replace(/[^a-zа-яё0-9]+/g, '_') + ':' + Math.random().toString(36).slice(2, 6);
        payload.is_custom = true;
        payload.group = payload.server_name ? 'server_extra' : 'general';
        payload.server_extra = !!payload.server_name;
        payload.section_id = payload.section_id || 'custom';
        payload.section_title = payload.section_title || 'Пользовательские правила';
        payload.command_templates = ['/tempmute {nick} {duration} п.п. {code}'];
        payload.legacy_codes = [];
        payload.examples = [];
        payload.detector_labels = [];
        payload.policy_ref = false;
        payload.slang = [];
        mockStore._mockRules.push(payload);
        mockStore.rules_meta.count = mockStore._mockRules.length;
        mockStore.rules_meta.sync_label = 'v' + mockStore.rules_meta.version + ' · ' + mockStore.rules_meta.count + ' правил';
        return Promise.resolve({ ok: true, rule: payload, rules_meta: Object.assign({}, mockStore.rules_meta) });
      }
      case 'update_custom_rule': {
        var uId = String(args[0] || '');
        var updates = args[1] || {};
        var targetRule = mockStore._mockRules.find(function (r) { return r.id === uId; });
        if (!targetRule) return Promise.resolve({ ok: false, error: 'Правило не найдено' });
        Object.assign(targetRule, updates, { id: uId, is_custom: true });
        return Promise.resolve({ ok: true, rule: targetRule, rules_meta: Object.assign({}, mockStore.rules_meta) });
      }
      case 'delete_custom_rule': {
        var dId = String(args[0] || '');
        var before = mockStore._mockRules.length;
        mockStore._mockRules = mockStore._mockRules.filter(function (r) { return r.id !== dId; });
        if (mockStore._mockRules.length === before) {
          return Promise.resolve({ ok: false, error: 'Правило не найдено' });
        }
        mockStore.config.pinned_rules = (mockStore.config.pinned_rules || []).filter(function (p) { return p !== dId; });
        mockStore.rules_meta.count = mockStore._mockRules.length;
        mockStore.rules_meta.sync_label = 'v' + mockStore.rules_meta.version + ' · ' + mockStore.rules_meta.count + ' правил';
        return Promise.resolve({
          ok: true,
          rules_meta: Object.assign({}, mockStore.rules_meta),
          pinned_rules: mockStore.config.pinned_rules.slice()
        });
      }
      case 'sync_rules_db':
        mockStore.rules_meta.sync_busy = true;
        mockStore.rules_meta.sync_label = 'Синхронизация…';
        handlePushEvent({ type: 'rules_status', rules_meta: Object.assign({}, mockStore.rules_meta) });
        window.setTimeout(function () {
          mockStore.rules_meta.sync_busy = false;
          mockStore.rules_meta.sync_state = 'up_to_date';
          mockStore.rules_meta.sync_label = 'v' + mockStore.rules_meta.version + ' · ' + mockStore.rules_meta.count + ' правил · актуальна';
          handlePushEvent({ type: 'rules_status', rules_meta: Object.assign({}, mockStore.rules_meta) });
        }, 650);
        return Promise.resolve({ started: true });
      case 'sync_triggers_pack':
        mockStore.pack_status.busy = true;
        mockStore.pack_status.label = 'Загрузка с GitHub…';
        handlePushEvent({ type: 'pack_status', pack_status: Object.assign({}, mockStore.pack_status) });
        window.setTimeout(function () {
          mockStore.pack_status.busy = false;
          mockStore.pack_status.state = 'up_to_date';
          mockStore.pack_status.label = 'v' + mockStore.pack_status.version + ' · ' + mockStore.pack_status.pattern_count + ' правил · актуален';
          handlePushEvent({ type: 'pack_status', pack_status: Object.assign({}, mockStore.pack_status) });
        }, 650);
        return Promise.resolve({ started: true });
      case 'get_active_warp_cooldowns':
        return Promise.resolve(mockStore.active_cooldowns.map(function (c) { return Object.assign({}, c); }));
      case 'play_test_sound':
        return Promise.resolve({ ok: true });
      case 'pick_file':
        return Promise.resolve({ ok: true, path: '', cancelled: true });
      case 'auto_detect_path':
        if (args[0] === 'launcher') return Promise.resolve({ ok: true, path: 'C:\\Users\\John\\Desktop\\McSkill.exe' });
        if (args[0] === 'clients') return Promise.resolve({ ok: true, path: 'C:\\Users\\John\\McSkill\\clients' });
        return Promise.resolve({ ok: true, path: '' });
      case 'launch_mcskill':
        return Promise.resolve({ ok: true, message: 'Запрос запуска лаунчера выполнен (демо)' });
      case 'open_data_dir':
      case 'open_log_file':
      case 'hide_to_tray':
      case 'quit_app':
        return Promise.resolve({ ok: true });
      case 'check_or_install_update':
        mockStore.update_status.state = 'up_to_date';
        mockStore.update_status.label = 'Версия ' + mockStore.app_version + ' · установлена последняя';
        handlePushEvent({ type: 'update_status', update_status: Object.assign({}, mockStore.update_status) });
        return Promise.resolve({ started: true, mode: 'check' });
      default:
        return Promise.resolve({ ok: true });
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Debounced Config Persistence                                           */
  /* ---------------------------------------------------------------------- */
  function queueConfigPatch(patch, immediate) {
    Object.assign(state.config, patch);
    Object.assign(state.pendingPatch, patch);
    if (immediate) {
      flushConfigPatch();
      return;
    }
    if (state.saveTimer) window.clearTimeout(state.saveTimer);
    state.saveTimer = window.setTimeout(flushConfigPatch, 180);
  }

  function flushConfigPatch() {
    if (state.saveTimer) {
      window.clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    var keys = Object.keys(state.pendingPatch);
    if (!keys.length) return;
    var payload = state.pendingPatch;
    state.pendingPatch = {};
    callApi('save_config', [payload]).then(function (res) {
      if (!res || res.ok === false) return;
      if (Array.isArray(res.invalid_regex)) {
        state.invalidRegex = res.invalid_regex;
        renderTriggerChips();
      }
      if (res.config && typeof res.config === 'object') {
        state.config = res.config;
      }
    });
  }

  /* ---------------------------------------------------------------------- */
  /* Theme, Sidebar, Navigation & Hotkeys                                   */
  /* ---------------------------------------------------------------------- */
  function applyTheme(theme, persist) {
    var norm = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', norm);
    var btn = $('btn-theme-toggle');
    if (btn) {
      var slot = qs('.icon-slot', btn);
      setIcon(slot, norm === 'dark' ? 'sun' : 'moon');
      btn.setAttribute('title', norm === 'dark' ? 'Светлая тема' : 'Тёмная тема');
    }
    setSegmentedActive($('seg-theme'), norm);
    state.config.ui_theme = norm;
    if (persist) {
      queueConfigPatch({ ui_theme: norm }, true);
    }
  }

  function setSegmentedActive(container, value) {
    if (!container) return;
    var btns = qsa('.hw-seg-btn', container);
    for (var i = 0; i < btns.length; i++) {
      var b = btns[i];
      var match = (b.getAttribute('data-value') || b.getAttribute('data-filter')) === value;
      b.classList.toggle('is-active', match);
    }
  }

  function applyCollapsedNavGroups() {
    var collapsed = new Set(Array.isArray(state.config.collapsed_nav_groups) ? state.config.collapsed_nav_groups : []);
    qsa('.nav-group[data-group]').forEach(function (groupEl) {
      var name = groupEl.getAttribute('data-group');
      var isCol = collapsed.has(name);
      groupEl.classList.toggle('is-collapsed', isCol);
      var toggle = qs('.nav-group-toggle', groupEl);
      if (toggle) toggle.setAttribute('aria-expanded', isCol ? 'false' : 'true');
    });
  }

  function toggleNavGroup(groupName, forceExpand) {
    var list = Array.isArray(state.config.collapsed_nav_groups)
      ? state.config.collapsed_nav_groups.slice()
      : [];
    var idx = list.indexOf(groupName);
    if (forceExpand === true) {
      if (idx === -1) return;
      list.splice(idx, 1);
    } else if (idx >= 0) {
      list.splice(idx, 1);
    } else {
      list.push(groupName);
    }
    state.config.collapsed_nav_groups = list;
    applyCollapsedNavGroups();
    queueConfigPatch({ collapsed_nav_groups: list }, false);
  }

  function navigateTo(pageKey) {
    if (PAGE_ORDER.indexOf(pageKey) === -1) return;
    state.activePage = pageKey;

    var parentGroup = NAV_PARENT[pageKey];
    if (parentGroup) toggleNavGroup(parentGroup, true);

    qsa('.nav-item[data-nav]').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-nav') === pageKey);
    });
    qsa('section.page[data-page]').forEach(function (sec) {
      sec.classList.toggle('is-active', sec.getAttribute('data-page') === pageKey);
    });

    if (pageKey === 'rules' && !state.rulesHits.length) {
      runRulesSearch();
    } else if (pageKey === 'detector') {
      refreshWarpCooldowns();
    }
  }

  function renderRuntimeAndPause() {
    var rt = state.runtime || {};
    var paused = !!state.paused;
    var activeLive = !!rt.java_running && !paused;

    var rtLauncherDot = $('rt-launcher-dot');
    var rtLauncherLbl = $('rt-launcher-label');
    var rtJavaDot = $('rt-java-dot');
    var rtJavaLbl = $('rt-java-label');
    var rtClientNick = $('rt-client-nick');

    if (rtLauncherDot) {
      rtLauncherDot.classList.toggle('is-ok', !!rt.launcher_running);
      rtLauncherDot.classList.remove('is-live');
    }
    if (rtLauncherLbl) {
      rtLauncherLbl.textContent = rt.launcher_running ? 'Лаунчер: запущен' : 'Лаунчер: закрыт';
    }
    if (rtJavaDot) {
      rtJavaDot.classList.toggle('is-ok', activeLive);
      rtJavaDot.classList.toggle('is-live', activeLive);
      rtJavaDot.classList.toggle('is-err', !rt.java_running && paused);
    }
    if (rtJavaLbl) {
      if (paused && rt.java_running) rtJavaLbl.textContent = 'Клиент Java: пауза';
      else if (rt.java_running) rtJavaLbl.textContent = 'Клиент Java: активен';
      else rtJavaLbl.textContent = 'Клиент Java: ожидание';
    }
    if (rtClientNick) {
      var parts = [];
      if (rt.client_name) parts.push(rt.client_name);
      if (rt.effective_nick) parts.push(rt.effective_nick);
      rtClientNick.textContent = parts.length ? parts.join(' · ') : 'Ожидание клиента';
    }

    var pauseBtn = $('btn-pause');
    if (pauseBtn) {
      pauseBtn.classList.toggle('is-active', paused);
      var iconSlot = qs('.icon-slot', pauseBtn);
      var labelSpan = pauseBtn.querySelector('span:last-child');
      setIcon(iconSlot, paused ? 'play' : 'pause');
      if (labelSpan) labelSpan.textContent = paused ? 'Возобновить' : 'Пауза';
    }

    var statJavaDot = $('stat-java-dot');
    var statJavaVal = $('stat-java-val');
    var statJavaSub = $('stat-java-sub');
    if (statJavaDot) {
      statJavaDot.classList.toggle('is-ok', activeLive);
      statJavaDot.classList.toggle('is-live', activeLive);
    }
    if (statJavaVal) {
      if (paused) statJavaVal.textContent = 'На паузе';
      else if (rt.java_running) statJavaVal.textContent = 'Активен';
      else statJavaVal.textContent = 'Ожидание';
    }
    if (statJavaSub) {
      clearEl(statJavaSub);
      statJavaSub.appendChild(el('span', 'hw-code', 'PID'));
      var pidText = Array.isArray(rt.java_pids) && rt.java_pids.length
        ? ' ' + rt.java_pids.join(', ')
        : ' —';
      statJavaSub.appendChild(document.createTextNode(pidText));
    }

    var statClientVal = $('stat-client-val');
    var statClientSub = $('stat-client-sub');
    if (statClientVal) statClientVal.textContent = rt.client_name || '—';
    if (statClientSub) {
      var nickText = rt.effective_nick || rt.detected_nick || 'не определён';
      statClientSub.textContent = 'Ник: ' + nickText;
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Page 1: Journal                                                        */
  /* ---------------------------------------------------------------------- */
  function renderJournalStats() {
    var total = Number((state.stats && state.stats.total) || 0);
    var violations = Number((state.stats && state.stats.violations) || 0);

    var totalEl = $('stat-total-count');
    if (totalEl) totalEl.textContent = String(total);

    var pmCount = 0;
    var modCount = 0;
    for (var i = 0; i < state.history.length; i++) {
      var k = state.history[i].kind;
      if (k === 'PM') pmCount += 1;
      else if (k === 'MOD') modCount += 1;
    }

    var deltaEl = $('stat-total-delta');
    if (deltaEl) {
      if (total > 0) {
        deltaEl.textContent = violations + ' нар. из ' + total + ' · ЛС ' + pmCount + ' · МОД ' + modCount;
      } else {
        deltaEl.textContent = '0 нар. из 0 событий';
      }
    }

    var meter = $('journal-dot-meter');
    if (meter) {
      if (total <= 0) {
        updateDotMeter(meter, JOURNAL_METER_DOTS, 0, 0, false);
      } else {
        var filledTotal = clamp(Math.min(JOURNAL_METER_DOTS, Math.max(2, Math.round((total / Math.max(total, 12)) * JOURNAL_METER_DOTS))), 0, JOURNAL_METER_DOTS);
        var violDots = violations > 0 ? Math.max(1, Math.round((violations / total) * filledTotal)) : 0;
        updateDotMeter(meter, JOURNAL_METER_DOTS, filledTotal, violDots, false);
      }
    }
  }

  function getFilteredHistory() {
    var filter = state.journalFilter;
    var q = state.journalQuery.trim().toLowerCase();
    var out = [];
    for (var i = state.history.length - 1; i >= 0; i--) {
      var e = state.history[i];
      if (filter !== 'all' && e.kind !== filter) continue;
      if (q) {
        var hay = [
          e.sender || '',
          e.text || '',
          e.server || '',
          (e.rule_codes || []).join(' '),
          (e.triggers || []).join(' ')
        ].join(' ').toLowerCase();
        if (hay.indexOf(q) === -1) continue;
      }
      out.push({ entry: e, key: buildHistoryKey(e, i) });
    }
    return out;
  }

  function buildFeedRowNode(item) {
    var e = item.entry;
    var row = el('div', 'feed-row');
    row.setAttribute('data-key', item.key);
    row.setAttribute('role', 'button');
    row.setAttribute('tabindex', '0');
    if (state.selectedHistoryKey === item.key) row.classList.add('is-selected');

    row.appendChild(el('span', 'feed-time', e.timestamp || '--:--:--'));

    var meta = KIND_META[e.kind] || { label: String(e.kind || 'СОБ'), cls: '' };
    var kindWrap = el('span', 'feed-kind ' + meta.cls);
    var dot = el('span', 'status-dot');
    if (e.kind === 'RULE' || isViolationEntry(e)) dot.classList.add('is-red');
    else if (e.kind === 'TRIGGER') dot.classList.add('is-ok');
    kindWrap.appendChild(dot);
    kindWrap.appendChild(document.createTextNode(meta.label));
    row.appendChild(kindWrap);

    var body = el('div', 'feed-body');
    if (e.server) {
      body.appendChild(el('span', 'hw-code', e.server));
    }
    if (e.sender) {
      body.appendChild(el('span', 'feed-sender', e.sender));
    }
    body.appendChild(el('span', 'feed-text', sanitizeUiText(e.text || '')));

    var codes = Array.isArray(e.rule_codes) ? e.rule_codes : [];
    for (var i = 0; i < codes.length; i++) {
      var codeStr = String(codes[i] || '').trim();
      var codeLow = codeStr.toLowerCase();
      var chipLabel = (codeLow === 'policy' || codeLow === 'политика') ? 'Политика' : ('п. ' + codeStr);
      body.appendChild(el('span', 'feed-rule-chip', chipLabel));
    }
    row.appendChild(body);

    row.addEventListener('click', function () {
      selectHistoryItem(item.key, e);
    });
    row.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        selectHistoryItem(item.key, e);
      }
    });
    return row;
  }

  function renderJournalList() {
    var list = $('journal-list');
    if (!list) return;
    var items = getFilteredHistory();
    clearEl(list);
    if (!items.length) {
      var msg = state.history.length ? 'По текущему фильтру записей нет' : 'Событий пока нет';
      list.appendChild(el('div', 'feed-empty', msg));
      return;
    }
    var frag = document.createDocumentFragment();
    for (var i = 0; i < items.length; i++) {
      frag.appendChild(buildFeedRowNode(items[i]));
    }
    list.appendChild(frag);
  }

  function prependHistoryEntryDOM(entry, index) {
    var list = $('journal-list');
    if (!list) return;
    var filter = state.journalFilter;
    var q = state.journalQuery.trim().toLowerCase();
    if (filter !== 'all' && entry.kind !== filter) return;
    if (q) {
      var hay = [
        entry.sender || '',
        entry.text || '',
        entry.server || '',
        (entry.rule_codes || []).join(' '),
        (entry.triggers || []).join(' ')
      ].join(' ').toLowerCase();
      if (hay.indexOf(q) === -1) return;
    }
    var empty = qs('.feed-empty', list);
    if (empty) clearEl(list);
    var row = buildFeedRowNode({ entry: entry, key: buildHistoryKey(entry, index) });
    if (list.firstChild) list.insertBefore(row, list.firstChild);
    else list.appendChild(row);
  }

  function selectHistoryItem(key, entry) {
    state.selectedHistoryKey = key;
    state.selectedHistoryEntry = entry;
    qsa('#journal-list .feed-row').forEach(function (row) {
      row.classList.toggle('is-selected', row.getAttribute('data-key') === key);
    });
    renderJournalActionBar();
  }

  function renderJournalActionBar() {
    var metaEl = $('journal-selected-meta');
    var btnNick = $('btn-j-copy-nick');
    var btnRule = $('btn-j-open-rule');
    var btnLine = $('btn-j-copy-line');
    var e = state.selectedHistoryEntry;

    if (!e) {
      if (metaEl) metaEl.textContent = 'Выберите запись для действий';
      if (btnNick) btnNick.disabled = true;
      if (btnRule) btnRule.disabled = true;
      if (btnLine) btnLine.disabled = true;
      return;
    }

    var parts = [e.timestamp || ''];
    if (e.server) parts.push(e.server);
    if (e.sender) parts.push(e.sender);
    var codes = Array.isArray(e.rule_codes) ? e.rule_codes : [];
    if (codes.length) {
      var formattedCodes = codes.map(function (c) {
        var cs = String(c || '').trim();
        var cl = cs.toLowerCase();
        return (cl === 'policy' || cl === 'политика') ? 'Политика' : ('п. ' + cs);
      });
      parts.push(formattedCodes.join(', '));
    }
    if (metaEl) metaEl.textContent = parts.filter(Boolean).join(' · ');

    if (btnNick) btnNick.disabled = !e.sender;
    if (btnRule) btnRule.disabled = !codes.length;
    if (btnLine) btnLine.disabled = false;
  }

  /* ---------------------------------------------------------------------- */
  /* Page 2: Rules Reference                                                */
  /* ---------------------------------------------------------------------- */
  function isRulePinned(rule) {
    var pinned = Array.isArray(state.config.pinned_rules) ? state.config.pinned_rules : [];
    return pinned.indexOf(rule.id) !== -1 || pinned.indexOf(rule.code) !== -1;
  }

  function isDetectorActiveForRule(rule) {
    var labels = Array.isArray(rule && rule.detector_labels) ? rule.detector_labels : [];
    if (!labels.length) return false;
    for (var i = 0; i < labels.length; i++) {
      var lbl = String(labels[i] || '');
      if (lbl.indexOf('4.1') !== -1) return !!state.config.mcskill_caps_enabled;
      if (lbl.indexOf('4.4') !== -1) return !!state.config.warp_ad_enabled;
    }
    return !!state.config.mcskill_rules_enabled;
  }

  function renderRulesMetaHeader() {
    var meta = state.rulesMeta || {};
    var headerEl = $('rules-version-meta');
    var sysLbl = $('lbl-rules-db-status');
    var syncBtn = $('btn-rules-sync');
    var sysBtn = $('btn-update-rules');

    var pieces = [];
    if (meta.version) pieces.push('v' + meta.version);
    if (meta.count !== undefined) pieces.push(meta.count + ' правил');
    if (meta.active_client) pieces.push(meta.active_client);
    if (meta.sync_busy) pieces.push('обновление');
    else if (meta.sync_state === 'error') pieces.push('ошибка сети');

    if (headerEl) {
      headerEl.textContent = pieces.length ? pieces.join(' · ') : 'Локальная база правил';
    }
    if (sysLbl) {
      sysLbl.textContent = meta.sync_label || (pieces.length ? pieces.join(' · ') : 'Локальная копия');
    }
    if (syncBtn) syncBtn.disabled = !!meta.sync_busy;
    if (sysBtn) sysBtn.disabled = !!meta.sync_busy;
  }

  function scheduleRulesSearch(delayMs) {
    if (state.rulesSearchTimer) window.clearTimeout(state.rulesSearchTimer);
    state.rulesSearchTimer = window.setTimeout(runRulesSearch, delayMs);
  }

  function updateRulesClearButton() {
    var btn = $('btn-rules-clear');
    var active = !!(state.rulesQuery.trim() || state.rulesTag || state.rulesGroup !== 'all');
    if (btn) btn.classList.toggle('hidden', !active);
  }

  function runRulesSearch() {
    state.rulesSearchTimer = null;
    updateRulesClearButton();
    var seq = ++state.searchSeq;

    var effQuery = state.rulesQuery.trim();
    var effTag = state.rulesTag;
    if (effTag === '__flood_caps__') {
      effTag = '';
      effQuery = effQuery ? (effQuery + ' флуд капс') : 'флуд капс';
    }

    callApi('search_rules', [{
      query: effQuery,
      group: state.rulesGroup,
      tag: effTag,
      limit: state.rulesLimit
    }]).then(function (res) {
      if (seq !== state.searchSeq || !res) return;
      state.rulesTotal = Number(res.total || 0);
      state.rulesHits = Array.isArray(res.hits) ? res.hits : [];
      if (Array.isArray(res.project_policy)) state.rulesProjectPolicy = res.project_policy;
      if (Array.isArray(res.principles)) state.rulesPrinciples = res.principles;

      renderRulesList();

      if (state.pendingRuleSelect) {
        var target = String(state.pendingRuleSelect).toLowerCase();
        state.pendingRuleSelect = null;
        var matched = state.rulesHits.find(function (h) {
          return h.rule.id.toLowerCase() === target || h.rule.code.toLowerCase() === target;
        });
        if (matched) {
          selectRuleHit(matched);
          return;
        }
      }

      if (state.selectedRuleId) {
        var stillThere = state.rulesHits.find(function (h) { return h.rule.id === state.selectedRuleId; });
        if (stillThere) {
          selectRuleHit(stillThere);
          return;
        }
      }

      if (state.rulesHits.length) {
        selectRuleHit(state.rulesHits[0]);
      } else {
        selectRuleHit(null);
      }
    });
  }

  function renderRulesList() {
    var countEl = $('rules-count-meta');
    if (countEl) countEl.textContent = state.rulesTotal + ' правил';

    var list = $('rules-list');
    if (!list) return;
    clearEl(list);

    if (!state.rulesHits.length) {
      list.appendChild(el('div', 'feed-empty', 'По этому запросу ничего не найдено'));
    } else {
      var frag = document.createDocumentFragment();
      for (var i = 0; i < state.rulesHits.length; i++) {
        frag.appendChild(buildRuleRowNode(state.rulesHits[i]));
      }
      list.appendChild(frag);
    }

    var moreBtn = $('btn-rules-more');
    if (moreBtn) {
      var remaining = state.rulesTotal - state.rulesHits.length;
      if (remaining > 0) {
        moreBtn.classList.remove('hidden');
        moreBtn.textContent = 'Показать ещё ' + Math.min(RULES_PAGE_STEP, remaining);
      } else {
        moreBtn.classList.add('hidden');
      }
    }
  }

  function buildRuleRowNode(hit) {
    var r = hit.rule;
    var row = el('div', 'rule-row');
    row.setAttribute('data-rule-id', r.id);
    row.setAttribute('role', 'button');
    row.setAttribute('tabindex', '0');
    if (state.selectedRuleId === r.id) row.classList.add('is-selected');

    var top = el('div', 'rule-row-top');
    var leftGroup = el('div', 'rule-d-title-row');
    var badgeCls = 'rule-code-badge';
    if (r.group === 'policy' || r.id === 'policy') badgeCls += ' is-policy';
    else if (r.is_custom) badgeCls += ' is-custom';
    leftGroup.appendChild(el('span', badgeCls, r.code));

    if (hit.legacy_matched) {
      leftGroup.appendChild(el('span', 'rule-row-meta', 'ранее ' + hit.legacy_matched));
    } else if (r.server_extra && r.server_name) {
      leftGroup.appendChild(el('span', 'rule-row-meta', r.server_name));
    }
    top.appendChild(leftGroup);

    var pinBtn = el('button', 'hw-btn-icon');
    pinBtn.type = 'button';
    pinBtn.style.width = '24px';
    pinBtn.style.height = '24px';
    pinBtn.setAttribute('aria-label', 'Закрепить правило');
    var pinned = isRulePinned(r);
    if (pinned) pinBtn.classList.add('is-active');
    setIcon(pinBtn, 'pin');
    pinBtn.addEventListener('click', function (ev) {
      ev.stopPropagation();
      togglePinForRule(r);
    });
    top.appendChild(pinBtn);
    row.appendChild(top);

    var titleEl = el('div', 'rule-row-title');
    appendHighlighted(titleEl, r.title || r.code, hit.title_spans);
    row.appendChild(titleEl);

    if (r.text) {
      var snipEl = el('div', 'rule-row-snippet');
      var preview = String(r.text).slice(0, 120);
      appendHighlighted(snipEl, preview, []);
      row.appendChild(snipEl);
    }

    row.addEventListener('click', function () {
      selectRuleHit(hit);
    });
    row.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        selectRuleHit(hit);
      }
    });
    return row;
  }

  function selectRuleHit(hit) {
    resetDeleteConfirm();
    state.selectedRuleHit = hit || null;
    state.selectedRuleId = hit ? hit.rule.id : null;

    qsa('#rules-list .rule-row').forEach(function (row) {
      row.classList.toggle('is-selected', hit && row.getAttribute('data-rule-id') === hit.rule.id);
    });

    var emptyEl = $('rule-detail-empty');
    var contentEl = $('rule-detail-content');
    if (!hit) {
      if (emptyEl) emptyEl.classList.remove('hidden');
      if (contentEl) contentEl.classList.add('hidden');
      return;
    }

    var r = hit.rule;
    if (emptyEl) emptyEl.classList.add('hidden');
    if (contentEl) contentEl.classList.remove('hidden');

    var codeEl = $('rule-d-code');
    if (codeEl) {
      codeEl.textContent = r.code;
      codeEl.className = 'rule-code-badge';
      if (r.group === 'policy' || r.id === 'policy') codeEl.classList.add('is-policy');
      else if (r.is_custom) codeEl.classList.add('is-custom');
    }

    var titleEl = $('rule-d-title');
    if (titleEl) {
      clearEl(titleEl);
      appendHighlighted(titleEl, r.title || r.code, hit.title_spans);
    }

    var metaEl = $('rule-d-meta');
    if (metaEl) {
      var mParts = [];
      function pushUniqueMeta(val) {
        var s = String(val || '').trim();
        if (!s) return;
        var sLow = s.toLowerCase();
        for (var mi = 0; mi < mParts.length; mi++) {
          var existingLow = mParts[mi].toLowerCase();
          if (existingLow === sLow || existingLow.indexOf(sLow) !== -1 || sLow.indexOf(existingLow) !== -1) {
            if (sLow.indexOf(existingLow) !== -1 && existingLow !== sLow && existingLow.indexOf('сервер') === 0) {
              mParts[mi] = s;
            }
            return;
          }
        }
        mParts.push(s);
      }
      pushUniqueMeta(r.section_title);
      pushUniqueMeta(r.server_name);
      if (r.is_custom) pushUniqueMeta('Пользовательское');
      pushUniqueMeta(hit.match_reason);
      metaEl.textContent = mParts.join(' · ');
    }

    var pinBtn = $('btn-rule-pin');
    if (pinBtn) pinBtn.classList.toggle('is-active', isRulePinned(r));

    var editBtn = $('btn-rule-edit');
    var delBtn = $('btn-rule-delete');
    if (editBtn) editBtn.classList.toggle('hidden', !r.is_custom);
    if (delBtn) delBtn.classList.toggle('hidden', !r.is_custom);

    var detStrip = $('rule-detector-strip');
    if (detStrip) {
      var labels = Array.isArray(r.detector_labels) ? r.detector_labels : [];
      if (labels.length) {
        var detOn = isDetectorActiveForRule(r);
        detStrip.classList.remove('hidden');
        detStrip.style.cursor = 'pointer';
        clearEl(detStrip);
        var dDot = el('span', 'status-dot ' + (detOn ? 'is-ok' : 'is-red'));
        detStrip.appendChild(dDot);
        var dTxt = detOn
          ? 'Авто-детектор активен: ' + labels.join(', ')
          : 'Авто-детектор выключен: ' + labels.join(', ');
        detStrip.appendChild(el('span', '', dTxt));
      } else {
        detStrip.classList.add('hidden');
      }
    }

    var textEl = $('rule-d-text');
    if (textEl) {
      clearEl(textEl);
      appendHighlighted(textEl, r.text || '', hit.text_spans);
    }

    var policyBlock = $('rule-policy-block');
    if (policyBlock) {
      if (r.policy_ref && state.rulesProjectPolicy.length) {
        policyBlock.classList.remove('hidden');
        renderPolicyBlock(policyBlock);
      } else {
        policyBlock.classList.add('hidden');
        clearEl(policyBlock);
      }
    }

    renderRuleSubblock($('rule-d-sanction'), 'Наказание', r.sanction_hint);

    var exText = Array.isArray(r.examples) && r.examples.length
      ? r.examples.map(function (x) { return '• ' + sanitizeUiText(x); }).join('\n')
      : '';
    renderRuleSubblock($('rule-d-examples'), 'Примеры', exText);

    var legacyArr = Array.isArray(r.legacy_codes) ? r.legacy_codes : [];
    var legacyText = legacyArr.length ? 'Прежние номера: ' + legacyArr.join(', ') : '';
    renderRuleSubblock($('rule-d-legacy'), 'Соответствие', legacyText);

    var cmdBtn = $('btn-copy-cmd');
    var hasCmd = Array.isArray(r.command_templates) && r.command_templates.length > 0;
    if (cmdBtn) cmdBtn.disabled = !hasCmd;
  }

  function renderPolicyBlock(container) {
    clearEl(container);
    var header = el('div', 'rule-row-top');
    header.style.cursor = 'pointer';
    header.appendChild(el('span', 'rule-subblock-label', 'Политика проекта (' + state.rulesProjectPolicy.length + ' пунктов)'));
    var toggleLabel = el('span', 'rule-subblock-label', state.policyExpanded ? 'Свернуть' : 'Развернуть');
    header.appendChild(toggleLabel);
    header.addEventListener('click', function () {
      state.policyExpanded = !state.policyExpanded;
      renderPolicyBlock(container);
    });
    container.appendChild(header);

    if (state.policyExpanded) {
      var list = el('div', 'rule-subblock-text');
      list.style.marginTop = '8px';
      list.textContent = state.rulesProjectPolicy.map(function (item, idx) {
        return (idx + 1) + '. ' + sanitizeUiText(item);
      }).join('\n');
      container.appendChild(list);
    }
  }

  function renderRuleSubblock(container, label, text) {
    if (!container) return;
    if (!text) {
      container.classList.add('hidden');
      clearEl(container);
      return;
    }
    container.classList.remove('hidden');
    clearEl(container);
    container.appendChild(el('div', 'rule-subblock-label', label));
    container.appendChild(el('div', 'rule-subblock-text', sanitizeUiText(text)));
  }

  function togglePinForRule(rule) {
    callApi('toggle_pin_rule', [rule.id]).then(function (res) {
      if (res && Array.isArray(res.pinned_rules)) {
        state.config.pinned_rules = res.pinned_rules;
      }
      renderRulesList();
      if (state.selectedRuleHit && state.selectedRuleHit.rule.id === rule.id) {
        var pinBtn = $('btn-rule-pin');
        if (pinBtn) pinBtn.classList.toggle('is-active', isRulePinned(rule));
      }
      if (state.rulesGroup === 'favorites') runRulesSearch();
    });
  }

  function resetDeleteConfirm() {
    if (state.deleteConfirmTimer) {
      window.clearTimeout(state.deleteConfirmTimer);
      state.deleteConfirmTimer = null;
    }
    state.deleteConfirmRuleId = null;
    var delBtn = $('btn-rule-delete');
    if (delBtn) {
      delBtn.classList.remove('is-active');
      delBtn.style.width = '';
      delBtn.style.padding = '';
      delBtn.style.borderRadius = '';
      setIcon(delBtn, 'trash');
      delBtn.setAttribute('title', 'Удалить');
    }
  }

  function openCustomRuleModal(existingRule) {
    var modal = $('modal-custom-rule');
    if (!modal) return;
    $('modal-rule-title').textContent = existingRule ? 'Изменить правило' : 'Своё правило';
    $('cr-id').value = existingRule ? existingRule.id : '';
    $('cr-code').value = existingRule ? existingRule.code : '';
    $('cr-section').value = existingRule ? (existingRule.section_title || '') : '';
    $('cr-server').value = existingRule ? (existingRule.server_name || '') : '';
    $('cr-title').value = existingRule ? (existingRule.title || '') : '';
    $('cr-text').value = existingRule ? (existingRule.text || '') : '';
    $('cr-keywords').value = existingRule && Array.isArray(existingRule.keywords) ? existingRule.keywords.join(', ') : '';
    $('cr-sanction').value = existingRule ? (existingRule.sanction_hint || '') : '';
    $('cr-error').textContent = '';
    modal.classList.remove('hidden');
    window.setTimeout(function () {
      $('cr-code').focus();
    }, 30);
  }

  function closeCustomRuleModal() {
    var modal = $('modal-custom-rule');
    if (modal) modal.classList.add('hidden');
  }

  function submitCustomRuleForm(ev) {
    ev.preventDefault();
    var id = $('cr-id').value.trim();
    var code = $('cr-code').value.trim();
    var title = $('cr-title').value.trim();
    var text = $('cr-text').value.trim();
    var errEl = $('cr-error');

    if (!code) {
      errEl.textContent = 'Укажите код правила';
      $('cr-code').focus();
      return;
    }
    if (!title) {
      errEl.textContent = 'Укажите название правила';
      $('cr-title').focus();
      return;
    }
    if (!text) {
      errEl.textContent = 'Заполните текст правила';
      $('cr-text').focus();
      return;
    }

    var kwRaw = $('cr-keywords').value.trim();
    var keywords = kwRaw
      ? kwRaw.split(',').map(function (s) { return s.trim(); }).filter(Boolean)
      : [];

    var payload = {
      code: code,
      section_title: $('cr-section').value.trim(),
      server_name: $('cr-server').value.trim(),
      title: title,
      text: text,
      keywords: keywords,
      sanction_hint: $('cr-sanction').value.trim()
    };

    var promise = id
      ? callApi('update_custom_rule', [id, payload])
      : callApi('add_custom_rule', [payload]);

    promise.then(function (res) {
      if (!res || !res.ok) {
        errEl.textContent = sanitizeUiText((res && res.error) || 'Не удалось сохранить правило');
        return;
      }
      if (res.rules_meta) state.rulesMeta = res.rules_meta;
      renderRulesMetaHeader();
      closeCustomRuleModal();
      state.pendingRuleSelect = res.rule ? res.rule.id : code;
      runRulesSearch();
      showToast(id ? 'Правило обновлено' : 'Правило добавлено', 'ok');
    });
  }

  /* ---------------------------------------------------------------------- */
  /* Page 3: Channels & Trigger Words                                       */
  /* ---------------------------------------------------------------------- */
  function renderTriggerChips() {
    var box = $('trigger-chips');
    if (!box) return;
    clearEl(box);
    var triggers = Array.isArray(state.config.triggers) ? state.config.triggers : [];
    var invalidSet = new Set(Array.isArray(state.invalidRegex) ? state.invalidRegex : []);

    if (!triggers.length) {
      box.appendChild(el('span', 'setting-desc', 'Список триггеров пуст'));
      return;
    }

    var frag = document.createDocumentFragment();
    triggers.forEach(function (word, idx) {
      var chip = el('span', 'hw-chip-removable');
      var isInvalid = invalidSet.has(word);
      if (isInvalid) {
        chip.style.borderColor = 'var(--accent-red)';
        chip.style.color = 'var(--accent-red)';
        chip.setAttribute('title', 'Некорректное регулярное выражение');
      }
      chip.appendChild(el('span', '', word));

      var removeBtn = el('button', 'hw-chip-remove');
      removeBtn.type = 'button';
      removeBtn.setAttribute('aria-label', 'Удалить ' + word);
      setIcon(removeBtn, 'x');
      removeBtn.addEventListener('click', function () {
        var next = (state.config.triggers || []).slice();
        next.splice(idx, 1);
        state.config.triggers = next;
        renderTriggerChips();
        queueConfigPatch({ triggers: next }, true);
      });
      chip.appendChild(removeBtn);
      frag.appendChild(chip);
    });
    box.appendChild(frag);
  }

  function addTriggerWordsFromInput() {
    var inp = $('inp-add-trig');
    if (!inp) return;
    var raw = inp.value.trim();
    if (!raw) return;

    var parts = raw.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    if (!parts.length) return;
    var current = Array.isArray(state.config.triggers) ? state.config.triggers.slice() : [];
    var added = 0;
    for (var i = 0; i < parts.length; i++) {
      if (current.indexOf(parts[i]) === -1) {
        current.push(parts[i]);
        added += 1;
      }
    }
    inp.value = '';
    if (added > 0) {
      state.config.triggers = current;
      renderTriggerChips();
      queueConfigPatch({ triggers: current }, true);
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Page 4: Detector & Warp Cooldowns                                      */
  /* ---------------------------------------------------------------------- */
  function renderPackStatus() {
    var ps = state.packStatus || {};
    var lbl = $('lbl-pack-status');
    var grp = $('lbl-pack-groups');
    var btn = $('btn-pack-sync');

    if (lbl) lbl.textContent = sanitizeUiText(ps.label || 'Пак не загружен');
    if (grp) {
      var groups = Array.isArray(ps.groups) ? ps.groups : [];
      grp.textContent = groups.length ? 'Группы: ' + groups.join(', ') : 'Группы: —';
    }
    if (btn) btn.disabled = !!ps.busy;
  }

  function refreshWarpCooldowns() {
    callApi('get_active_warp_cooldowns', []).then(function (list) {
      if (Array.isArray(list)) {
        state.activeCooldowns = list;
        renderWarpCooldowns();
      }
    });
  }

  function renderWarpCooldowns() {
    var badge = $('badge-cd-count');
    var box = $('warp-cd-list');
    var cds = Array.isArray(state.activeCooldowns) ? state.activeCooldowns : [];
    if (badge) badge.textContent = String(cds.length);
    if (!box) return;
    clearEl(box);

    if (!cds.length) {
      box.appendChild(el('div', 'feed-empty', 'Активных кулдаунов сейчас нет'));
      return;
    }

    var frag = document.createDocumentFragment();
    for (var i = 0; i < cds.length; i++) {
      var cd = cds[i];
      var row = el('div', 'warp-cd-row');

      var left = el('div', 'setting-info');
      left.appendChild(el('div', 'warp-cd-name', '/warp ' + String(cd.warp || '')));
      left.appendChild(el('div', 'setting-desc', 'Игрок: ' + String(cd.sender || '—')));
      row.appendChild(left);

      var right = el('div', 'setting-controls');
      var meter = el('div', 'dot-matrix-meter');
      var totalSec = Math.max(60, (Number(cd.cooldown_min) || state.config.warp_ad_cooldown_min || 10) * 60);
      var rem = Math.max(0, Number(cd.remaining_sec) || 0);
      var ratio = clamp(rem / totalSec, 0, 1);
      var filled = Math.max(1, Math.round(ratio * CD_METER_DOTS));
      var peak = rem <= 60 ? filled : 0;
      updateDotMeter(meter, CD_METER_DOTS, filled, peak, false);
      right.appendChild(meter);
      right.appendChild(el('span', 'warp-cd-meta', formatMmSs(rem)));
      row.appendChild(right);

      frag.appendChild(row);
    }
    box.appendChild(frag);
  }

  /* ---------------------------------------------------------------------- */
  /* Page 5: Sound                                                          */
  /* ---------------------------------------------------------------------- */
  function populateSoundSelects() {
    var presets = Array.isArray(state.soundPresets) && state.soundPresets.length
      ? state.soundPresets
      : null;
    if (!presets) return;
    ['sel-snd-pm', 'sel-snd-mod', 'sel-snd-trigger'].forEach(function (id) {
      var sel = $(id);
      if (!sel) return;
      clearEl(sel);
      for (var i = 0; i < presets.length; i++) {
        var opt = document.createElement('option');
        opt.value = presets[i].id;
        opt.textContent = presets[i].label;
        sel.appendChild(opt);
      }
    });
  }

  function updateSoundMeter(vol) {
    var meter = $('sound-dot-meter');
    if (!meter) return;
    var pct = clamp(vol, 0, 100);
    var filled = Math.round((pct / 100) * SOUND_METER_DOTS);
    var peak = pct > 85 ? 2 : 0;
    updateDotMeter(meter, SOUND_METER_DOTS, filled, peak, true);
  }

  /* ---------------------------------------------------------------------- */
  /* Page 6: HUD Preview                                                    */
  /* ---------------------------------------------------------------------- */
  function updateHudPreview() {
    var corner = state.config.popup_corner || 'bottom-right';
    var opacity = clamp(Number(state.config.popup_opacity) || 0.94, 0.65, 1.0);
    var scale = clamp(Number(state.config.popup_scale) || 1.0, 0.75, 1.5);
    var fontSize = clamp(Number(state.config.popup_font_size) || 9, 8, 16);

    var sel = $('sel-hud-corner');
    if (sel && sel.value !== corner) sel.value = corner;

    qsa('.hud-corner-dot[data-corner]').forEach(function (btn) {
      btn.classList.toggle('is-active', btn.getAttribute('data-corner') === corner);
    });

    var toast = $('hud-preview-toast');
    if (toast) {
      toast.setAttribute('data-pos', corner);
      toast.style.opacity = state.config.popup_enabled === false ? '0.3' : String(opacity);
      var originY = corner.indexOf('top') === 0 ? 'top' : 'bottom';
      var originX = corner.indexOf('left') !== -1 ? 'left' : 'right';
      toast.style.transformOrigin = originY + ' ' + originX;
      toast.style.transform = 'scale(' + scale.toFixed(2) + ')';

      var bodyEl = qs('.hud-toast-body', toast);
      if (bodyEl) {
        bodyEl.style.fontSize = Math.round((fontSize / 9) * 11) + 'px';
      }
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Page 7: System & Updates                                               */
  /* ---------------------------------------------------------------------- */
  function renderUpdateStatus() {
    var us = state.updateStatus || {};
    var lbl = $('lbl-update-status');
    var btn = $('btn-update-app');
    if (lbl) lbl.textContent = sanitizeUiText(us.label || 'Проверка не выполнялась');
    if (btn) {
      btn.disabled = us.state === 'checking' || us.state === 'downloading';
      var span = btn.querySelector('span:last-child');
      if (span) span.textContent = sanitizeUiText(us.btn_text || 'Проверить');
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Apply Full Bootstrap Config -> Controls                                */
  /* ---------------------------------------------------------------------- */
  function syncControlsFromConfig() {
    var c = state.config;

    applyTheme(c.ui_theme || 'dark', false);
    applyCollapsedNavGroups();

    // Channels
    $('tog-pm').checked = c.pm_enabled !== false;
    setSegmentedActive($('seg-pm'), c.pm_mode === 'triggers' ? 'incoming' : 'all');
    $('tog-mod').checked = c.mod_enabled !== false;
    setSegmentedActive($('seg-mod'), c.mod_mode === 'triggers' ? 'keywords' : 'all');
    $('tog-global').checked = !!c.global_local_triggers_enabled;
    $('tog-ignore-own').checked = c.ignore_own_messages !== false;
    $('inp-nick').value = c.player_nick || '';
    $('chk-regex').checked = !!c.use_regex;
    renderTriggerChips();

    // Rules copy duration
    var durSel = $('rule-copy-duration');
    if (durSel && ALLOWED_DURATIONS.indexOf(c.selected_rule_duration) !== -1) {
      durSel.value = c.selected_rule_duration;
    }

    // Detector
    $('tog-rules-42').checked = c.mcskill_rules_enabled !== false;
    $('tog-caps-41').checked = !!c.mcskill_caps_enabled;
    $('tog-warp-44').checked = c.warp_ad_enabled !== false;
    var warpMin = clamp(c.warp_ad_cooldown_min || 10, 1, 60);
    $('sld-warp-cd').value = String(warpMin);
    $('lbl-warp-cd').textContent = warpMin + ' мин';
    $('tog-auto-pack').checked = c.auto_update_triggers_pack !== false;

    // Sound
    populateSoundSelects();
    $('tog-sound-enabled').checked = c.sound_enabled !== false;
    var masterVol = clamp(c.sound_volume !== undefined ? c.sound_volume : 65, 0, 100);
    $('sld-master-vol').value = String(masterVol);
    $('lbl-master-vol').textContent = masterVol + '%';
    updateSoundMeter(masterVol);

    var cdSec = clamp(c.sound_cooldown_sec !== undefined ? c.sound_cooldown_sec : 1.5, 0, 10);
    $('sld-cooldown').value = String(cdSec);
    $('lbl-cooldown').textContent = cdSec.toFixed(cdSec % 1 === 0 ? 0 : 1) + ' с';

    $('sel-snd-pm').value = c.pm_sound_preset || 'marimba_warm';
    $('sld-vol-pm').value = String(clamp(c.pm_volume !== undefined ? c.pm_volume : 75, 0, 100));
    $('lbl-vol-pm').textContent = $('sld-vol-pm').value + '%';

    $('sel-snd-mod').value = c.mod_sound_preset || 'wood_tap';
    $('sld-vol-mod').value = String(clamp(c.mod_volume !== undefined ? c.mod_volume : 70, 0, 100));
    $('lbl-vol-mod').textContent = $('sld-vol-mod').value + '%';

    $('sel-snd-trigger').value = c.trigger_sound_preset || 'velvet_chord';
    $('sld-vol-trigger').value = String(clamp(c.trigger_volume !== undefined ? c.trigger_volume : 80, 0, 100));
    $('lbl-vol-trigger').textContent = $('sld-vol-trigger').value + '%';

    $('inp-wav').value = c.custom_wav_path || '';

    // HUD
    $('tog-hud-enabled').checked = c.popup_enabled !== false;
    $('sel-hud-corner').value = CORNER_OPTIONS.indexOf(c.popup_corner) !== -1 ? c.popup_corner : 'bottom-right';
    var hudDur = clamp(c.popup_duration_sec !== undefined ? c.popup_duration_sec : 6, 2, 15);
    $('sld-hud-dur').value = String(Math.round(hudDur));
    $('lbl-hud-dur').textContent = Math.round(hudDur) + ' с';

    var hudOp = clamp(Math.round((c.popup_opacity !== undefined ? c.popup_opacity : 0.94) * 100), 65, 100);
    $('sld-hud-opacity').value = String(hudOp);
    $('lbl-hud-opacity').textContent = hudOp + '%';

    var hudScale = clamp(Math.round((c.popup_scale !== undefined ? c.popup_scale : 1.0) * 100), 75, 150);
    $('sld-hud-scale').value = String(hudScale);
    $('lbl-hud-scale').textContent = hudScale + '%';

    var hudFont = clamp(Math.round(c.popup_font_size !== undefined ? c.popup_font_size : 9), 8, 16);
    $('sld-hud-font').value = String(hudFont);
    $('lbl-hud-font').textContent = hudFont + ' pt';

    $('tog-hud-click').checked = !!c.popup_click_through;
    updateHudPreview();

    // System
    $('tog-only-java').checked = c.only_when_java_running !== false;
    $('tog-min-tray').checked = c.minimize_to_tray !== false;
    $('inp-path-launcher').value = c.mcskill_exe_path || '';
    $('inp-path-clients').value = c.clients_dir || '';
    $('inp-path-log').value = c.custom_log_path || '';
    $('tog-auto-rules-db').checked = c.auto_update_rules_db !== false;
  }

  /* Align HTML slider attributes with config.py clamping ranges */
  function alignSliderBounds() {
    var warp = $('sld-warp-cd');
    if (warp) { warp.min = '1'; warp.max = '60'; warp.step = '1'; }

    var cd = $('sld-cooldown');
    if (cd) { cd.min = '0'; cd.max = '10'; cd.step = '0.5'; }

    var hDur = $('sld-hud-dur');
    if (hDur) { hDur.min = '2'; hDur.max = '15'; hDur.step = '1'; }

    var hOp = $('sld-hud-opacity');
    if (hOp) { hOp.min = '65'; hOp.max = '100'; hOp.step = '1'; }

    var hScale = $('sld-hud-scale');
    if (hScale) { hScale.min = '75'; hScale.max = '150'; hScale.step = '5'; }

    var hFont = $('sld-hud-font');
    if (hFont) { hFont.min = '8'; hFont.max = '16'; hFont.step = '1'; }
  }

  /* ---------------------------------------------------------------------- */
  /* Push Event Dispatcher (window.__mcskillPush)                           */
  /* ---------------------------------------------------------------------- */
  function handlePushEvent(ev) {
    if (!ev || typeof ev !== 'object') return;
    switch (ev.type) {
      case 'history_entry':
        if (ev.entry) {
          state.history.push(ev.entry);
          if (state.history.length > 300) state.history = state.history.slice(-300);
          if (ev.stats) state.stats = ev.stats;
          renderJournalStats();
          prependHistoryEntryDOM(ev.entry, state.history.length - 1);
        }
        break;
      case 'history_cleared':
        state.history = [];
        state.stats = ev.stats || { total: 0, violations: 0 };
        state.selectedHistoryKey = null;
        state.selectedHistoryEntry = null;
        renderJournalStats();
        renderJournalList();
        renderJournalActionBar();
        break;
      case 'runtime':
        if (ev.runtime) state.runtime = ev.runtime;
        if (ev.stats) state.stats = ev.stats;
        renderRuntimeAndPause();
        renderJournalStats();
        break;
      case 'paused':
        state.paused = !!ev.paused;
        renderRuntimeAndPause();
        break;
      case 'pack_status':
        if (ev.pack_status) state.packStatus = ev.pack_status;
        renderPackStatus();
        break;
      case 'rules_status':
        if (ev.rules_meta) {
          var prevCount = state.rulesMeta.count;
          state.rulesMeta = ev.rules_meta;
          renderRulesMetaHeader();
          if (prevCount !== undefined && prevCount !== ev.rules_meta.count && state.activePage === 'rules') {
            runRulesSearch();
          }
        }
        break;
      case 'update_status':
        if (ev.update_status) state.updateStatus = ev.update_status;
        renderUpdateStatus();
        break;
      case 'warp_cooldowns':
        if (Array.isArray(ev.cooldowns)) {
          state.activeCooldowns = ev.cooldowns;
          renderWarpCooldowns();
        }
        break;
      default:
        break;
    }
  }

  window.__mcskillPush = handlePushEvent;

  /* ---------------------------------------------------------------------- */
  /* Event Binding                                                          */
  /* ---------------------------------------------------------------------- */
  function bindToggle(id, configKey, onChange) {
    var input = $(id);
    if (!input) return;
    input.addEventListener('change', function () {
      var patch = {};
      patch[configKey] = !!input.checked;
      queueConfigPatch(patch, false);
      if (onChange) onChange(!!input.checked);
    });
  }

  function bindEvents() {
    // Sidebar nav groups
    qsa('.nav-group-toggle').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var group = btn.closest('.nav-group');
        if (group) toggleNavGroup(group.getAttribute('data-group'));
      });
    });

    // Sidebar nav items
    qsa('.nav-item[data-nav]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        navigateTo(btn.getAttribute('data-nav'));
      });
    });

    // Theme toggle
    $('btn-theme-toggle').addEventListener('click', function () {
      applyTheme(state.config.ui_theme === 'light' ? 'dark' : 'light', true);
    });
    qsa('#seg-theme .hw-seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        applyTheme(btn.getAttribute('data-value'), true);
      });
    });

    // Sidebar runtime & tray/quit
    $('btn-launch-mcskill').addEventListener('click', function () {
      callApi('launch_mcskill', []).then(function (res) {
        if (res && res.message) showToast(res.message, res.ok ? 'ok' : 'err');
      });
    });
    $('btn-tray-hide').addEventListener('click', function () {
      flushConfigPatch();
      callApi('hide_to_tray', []);
    });
    $('btn-quit').addEventListener('click', function () {
      flushConfigPatch();
      callApi('quit_app', []);
    });

    // Global hotkeys (layout-independent via event.code)
    document.addEventListener('keydown', function (ev) {
      var modal = $('modal-custom-rule');
      var modalOpen = modal && !modal.classList.contains('hidden');

      if (ev.code === 'Escape') {
        if (modalOpen) {
          ev.preventDefault();
          closeCustomRuleModal();
          return;
        }
        if (state.activePage === 'rules' && (state.rulesQuery || state.rulesTag || state.rulesGroup !== 'all')) {
          ev.preventDefault();
          state.rulesQuery = '';
          state.rulesTag = '';
          state.rulesGroup = 'all';
          state.rulesLimit = RULES_PAGE_STEP;
          $('rules-search').value = '';
          qsa('#rules-section-chips .hw-chip').forEach(function (c) {
            c.classList.toggle('is-active', c.getAttribute('data-group') === 'all');
          });
          qsa('#rules-tag-chips .hw-chip').forEach(function (c) {
            c.classList.remove('is-active');
          });
          runRulesSearch();
        }
        return;
      }

      if (ev.ctrlKey || ev.metaKey) {
        if (ev.code === 'KeyK') {
          ev.preventDefault();
          navigateTo('rules');
          var sInp = $('rules-search');
          if (sInp) {
            sInp.focus();
            sInp.select();
          }
          return;
        }
        if (ev.code === 'KeyP') {
          ev.preventDefault();
          callApi('toggle_pause', []).then(function (res) {
            if (res && typeof res.paused === 'boolean') {
              state.paused = res.paused;
              renderRuntimeAndPause();
            }
          });
          return;
        }
        if (ev.code.indexOf('Digit') === 0) {
          var num = Number(ev.code.slice(5));
          if (num >= 1 && num <= 7) {
            ev.preventDefault();
            navigateTo(PAGE_ORDER[num - 1]);
          }
        }
      }
    });

    // Page 1: Journal
    $('btn-pause').addEventListener('click', function () {
      callApi('toggle_pause', []).then(function (res) {
        if (res && typeof res.paused === 'boolean') {
          state.paused = res.paused;
          renderRuntimeAndPause();
        }
      });
    });
    $('btn-test-alert').addEventListener('click', function () {
      callApi('trigger_test_alert', []);
    });
    $('journal-search').addEventListener('input', function (ev) {
      state.journalQuery = ev.target.value;
      renderJournalList();
    });
    qsa('#journal-filters .hw-seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        state.journalFilter = btn.getAttribute('data-filter') || 'all';
        setSegmentedActive($('journal-filters'), state.journalFilter);
        renderJournalList();
      });
    });
    $('btn-clear-history').addEventListener('click', function () {
      callApi('clear_history', []);
    });
    $('btn-j-copy-nick').addEventListener('click', function (ev) {
      if (state.selectedHistoryEntry && state.selectedHistoryEntry.sender) {
        copyWithFeedback(state.selectedHistoryEntry.sender, ev.currentTarget, 'Ник скопирован');
      }
    });
    $('btn-j-copy-line').addEventListener('click', function (ev) {
      var e = state.selectedHistoryEntry;
      if (!e) return;
      var line = '[' + (e.timestamp || '') + '] ' + (e.sender ? e.sender + ': ' : '') + (e.text || '');
      copyWithFeedback(line, ev.currentTarget, 'Строка скопирована');
    });
    $('btn-j-open-rule').addEventListener('click', function () {
      var e = state.selectedHistoryEntry;
      if (!e || !Array.isArray(e.rule_codes) || !e.rule_codes.length) return;
      var code = e.rule_codes[0];
      if (e.sender) $('rule-copy-nick').value = e.sender;
      state.rulesQuery = code;
      state.rulesGroup = 'all';
      state.rulesTag = '';
      state.rulesLimit = RULES_PAGE_STEP;
      state.pendingRuleSelect = code;
      $('rules-search').value = code;
      qsa('#rules-section-chips .hw-chip').forEach(function (c) {
        c.classList.toggle('is-active', c.getAttribute('data-group') === 'all');
      });
      qsa('#rules-tag-chips .hw-chip').forEach(function (c) { c.classList.remove('is-active'); });
      navigateTo('rules');
      runRulesSearch();
    });

    // Page 2: Rules
    $('rules-search').addEventListener('input', function (ev) {
      state.rulesQuery = ev.target.value;
      state.rulesLimit = RULES_PAGE_STEP;
      scheduleRulesSearch(60);
    });
    $('btn-rules-clear').addEventListener('click', function () {
      state.rulesQuery = '';
      state.rulesTag = '';
      state.rulesGroup = 'all';
      state.rulesLimit = RULES_PAGE_STEP;
      $('rules-search').value = '';
      qsa('#rules-section-chips .hw-chip').forEach(function (c) {
        c.classList.toggle('is-active', c.getAttribute('data-group') === 'all');
      });
      qsa('#rules-tag-chips .hw-chip').forEach(function (c) { c.classList.remove('is-active'); });
      runRulesSearch();
      $('rules-search').focus();
    });
    qsa('#rules-section-chips .hw-chip').forEach(function (chip) {
      chip.addEventListener('click', function () {
        state.rulesGroup = chip.getAttribute('data-group') || 'all';
        state.rulesLimit = RULES_PAGE_STEP;
        qsa('#rules-section-chips .hw-chip').forEach(function (c) {
          c.classList.toggle('is-active', c === chip);
        });
        runRulesSearch();
      });
    });
    qsa('#rules-tag-chips .hw-chip').forEach(function (chip) {
      chip.addEventListener('click', function () {
        var tag = chip.getAttribute('data-tag') || '';
        state.rulesTag = (state.rulesTag === tag) ? '' : tag;
        state.rulesLimit = RULES_PAGE_STEP;
        qsa('#rules-tag-chips .hw-chip').forEach(function (c) {
          c.classList.toggle('is-active', c.getAttribute('data-tag') === state.rulesTag);
        });
        runRulesSearch();
      });
    });
    $('btn-rules-more').addEventListener('click', function () {
      state.rulesLimit += RULES_PAGE_STEP;
      runRulesSearch();
    });
    $('btn-rules-sync').addEventListener('click', function () {
      callApi('sync_rules_db', [true]);
    });
    $('btn-rule-add-custom').addEventListener('click', function () {
      openCustomRuleModal(null);
    });
    $('btn-rule-pin').addEventListener('click', function () {
      if (state.selectedRuleHit) togglePinForRule(state.selectedRuleHit.rule);
    });
    $('btn-rule-edit').addEventListener('click', function () {
      if (state.selectedRuleHit && state.selectedRuleHit.rule.is_custom) {
        openCustomRuleModal(state.selectedRuleHit.rule);
      }
    });
    $('btn-rule-delete').addEventListener('click', function (ev) {
      var hit = state.selectedRuleHit;
      if (!hit || !hit.rule.is_custom) return;
      var btn = ev.currentTarget;
      if (state.deleteConfirmRuleId !== hit.rule.id) {
        state.deleteConfirmRuleId = hit.rule.id;
        btn.classList.add('is-active');
        btn.style.width = 'auto';
        btn.style.padding = '0 10px';
        btn.style.borderRadius = '8px';
        btn.textContent = 'Подтвердить';
        btn.setAttribute('title', 'Нажмите ещё раз для удаления');
        if (state.deleteConfirmTimer) window.clearTimeout(state.deleteConfirmTimer);
        state.deleteConfirmTimer = window.setTimeout(resetDeleteConfirm, 3000);
        return;
      }
      resetDeleteConfirm();
      callApi('delete_custom_rule', [hit.rule.id]).then(function (res) {
        if (res && res.ok) {
          if (res.rules_meta) state.rulesMeta = res.rules_meta;
          if (Array.isArray(res.pinned_rules)) state.config.pinned_rules = res.pinned_rules;
          renderRulesMetaHeader();
          state.selectedRuleId = null;
          runRulesSearch();
          showToast('Правило удалено', 'ok');
        } else {
          showToast((res && res.error) || 'Не удалось удалить', 'err');
        }
      });
    });
    $('rule-detector-strip').addEventListener('click', function () {
      navigateTo('detector');
    });
    $('rule-copy-duration').addEventListener('change', function (ev) {
      queueConfigPatch({ selected_rule_duration: ev.target.value }, false);
    });
    $('btn-copy-code').addEventListener('click', function (ev) {
      if (!state.selectedRuleHit) return;
      var txt = 'п.п. ' + state.selectedRuleHit.rule.code;
      copyWithFeedback(txt, ev.currentTarget, 'Код скопирован');
    });
    $('btn-copy-quote').addEventListener('click', function (ev) {
      if (!state.selectedRuleHit) return;
      var r = state.selectedRuleHit.rule;
      var shortText = String(r.title || r.text || '').trim();
      if (shortText.length > 140) shortText = shortText.slice(0, 137) + '…';
      var quote = 'п.п. ' + r.code + ' — ' + shortText + ' (mcskill.net/rules)';
      copyWithFeedback(quote, ev.currentTarget, 'Цитата скопирована');
    });
    $('btn-copy-cmd').addEventListener('click', function (ev) {
      if (!state.selectedRuleHit) return;
      var r = state.selectedRuleHit.rule;
      var tpl = Array.isArray(r.command_templates) && r.command_templates.length ? r.command_templates[0] : '';
      if (!tpl) return;
      var nick = $('rule-copy-nick').value.trim() || '{nick}';
      var dur = $('rule-copy-duration').value || '1h';
      var cmd = tpl
        .replace(/\{nick\}/g, nick)
        .replace(/\{duration\}/g, dur)
        .replace(/\{code\}/g, r.code);
      copyWithFeedback(cmd, ev.currentTarget, 'Команда скопирована');
    });

    // Custom rule modal
    $('btn-modal-close').addEventListener('click', closeCustomRuleModal);
    $('btn-modal-cancel').addEventListener('click', closeCustomRuleModal);
    $('modal-custom-rule').addEventListener('click', function (ev) {
      if (ev.target === ev.currentTarget) closeCustomRuleModal();
    });
    $('form-custom-rule').addEventListener('submit', submitCustomRuleForm);

    // Page 3: Channels
    bindToggle('tog-pm', 'pm_enabled');
    qsa('#seg-pm .hw-seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var val = btn.getAttribute('data-value');
        setSegmentedActive($('seg-pm'), val);
        queueConfigPatch({ pm_mode: val === 'incoming' ? 'triggers' : 'all' }, false);
      });
    });
    bindToggle('tog-mod', 'mod_enabled');
    qsa('#seg-mod .hw-seg-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var val = btn.getAttribute('data-value');
        setSegmentedActive($('seg-mod'), val);
        queueConfigPatch({ mod_mode: val === 'keywords' ? 'triggers' : 'all' }, false);
      });
    });
    bindToggle('tog-global', 'global_local_triggers_enabled');
    bindToggle('tog-ignore-own', 'ignore_own_messages');
    $('inp-nick').addEventListener('input', function (ev) {
      queueConfigPatch({ player_nick: ev.target.value.trim() }, false);
    });
    $('chk-regex').addEventListener('change', function (ev) {
      queueConfigPatch({ use_regex: !!ev.target.checked }, true);
    });
    $('btn-add-trig').addEventListener('click', addTriggerWordsFromInput);
    $('inp-add-trig').addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        addTriggerWordsFromInput();
      }
    });

    // Page 4: Detector
    bindToggle('tog-rules-42', 'mcskill_rules_enabled', refreshSelectedRuleDetectorStrip);
    bindToggle('tog-caps-41', 'mcskill_caps_enabled', refreshSelectedRuleDetectorStrip);
    bindToggle('tog-warp-44', 'warp_ad_enabled', refreshSelectedRuleDetectorStrip);
    $('sld-warp-cd').addEventListener('input', function (ev) {
      var val = clamp(ev.target.value, 1, 60);
      $('lbl-warp-cd').textContent = val + ' мин';
      queueConfigPatch({ warp_ad_cooldown_min: val }, false);
    });
    bindToggle('tog-auto-pack', 'auto_update_triggers_pack');
    $('btn-pack-sync').addEventListener('click', function () {
      callApi('sync_triggers_pack', [true]);
    });
    $('btn-cd-refresh').addEventListener('click', refreshWarpCooldowns);

    // Page 5: Sound
    bindToggle('tog-sound-enabled', 'sound_enabled');
    $('sld-master-vol').addEventListener('input', function (ev) {
      var val = clamp(ev.target.value, 0, 100);
      $('lbl-master-vol').textContent = val + '%';
      updateSoundMeter(val);
      queueConfigPatch({ sound_volume: val }, false);
    });
    $('sld-cooldown').addEventListener('input', function (ev) {
      var val = clamp(ev.target.value, 0, 10);
      $('lbl-cooldown').textContent = val.toFixed(val % 1 === 0 ? 0 : 1) + ' с';
      queueConfigPatch({ sound_cooldown_sec: val }, false);
    });

    function bindSoundChannel(kind, selId, sldId, lblId, btnId, presetKey, volKey) {
      $(selId).addEventListener('change', function (ev) {
        var patch = {};
        patch[presetKey] = ev.target.value;
        queueConfigPatch(patch, false);
      });
      $(sldId).addEventListener('input', function (ev) {
        var val = clamp(ev.target.value, 0, 100);
        $(lblId).textContent = val + '%';
        var patch = {};
        patch[volKey] = val;
        queueConfigPatch(patch, false);
      });
      $(btnId).addEventListener('click', function () {
        flushConfigPatch();
        callApi('play_test_sound', [kind]);
      });
    }

    bindSoundChannel('PM', 'sel-snd-pm', 'sld-vol-pm', 'lbl-vol-pm', 'btn-test-pm', 'pm_sound_preset', 'pm_volume');
    bindSoundChannel('MOD', 'sel-snd-mod', 'sld-vol-mod', 'lbl-vol-mod', 'btn-test-mod', 'mod_sound_preset', 'mod_volume');
    bindSoundChannel('TRIGGER', 'sel-snd-trigger', 'sld-vol-trigger', 'lbl-vol-trigger', 'btn-test-trigger', 'trigger_sound_preset', 'trigger_volume');

    $('btn-pick-wav').addEventListener('click', function () {
      callApi('pick_file', ['wav']).then(function (res) {
        if (res && res.ok && !res.cancelled && res.path) {
          $('inp-wav').value = res.path;
          state.config.custom_wav_path = res.path;
          showToast('Файл выбран', 'ok');
        }
      });
    });
    $('btn-clear-wav').addEventListener('click', function () {
      $('inp-wav').value = '';
      queueConfigPatch({ custom_wav_path: '' }, true);
      showToast('Свой файл сброшен', 'ok');
    });

    // Page 6: HUD
    bindToggle('tog-hud-enabled', 'popup_enabled', updateHudPreview);
    bindToggle('tog-hud-click', 'popup_click_through');
    $('sel-hud-corner').addEventListener('change', function (ev) {
      var corner = CORNER_OPTIONS.indexOf(ev.target.value) !== -1 ? ev.target.value : 'bottom-right';
      queueConfigPatch({ popup_corner: corner }, false);
      updateHudPreview();
    });
    $('sld-hud-dur').addEventListener('input', function (ev) {
      var val = clamp(ev.target.value, 2, 15);
      $('lbl-hud-dur').textContent = val + ' с';
      queueConfigPatch({ popup_duration_sec: val }, false);
    });
    $('sld-hud-opacity').addEventListener('input', function (ev) {
      var pct = clamp(ev.target.value, 65, 100);
      $('lbl-hud-opacity').textContent = pct + '%';
      state.config.popup_opacity = Number((pct / 100).toFixed(2));
      updateHudPreview();
      queueConfigPatch({ popup_opacity: state.config.popup_opacity }, false);
    });
    $('sld-hud-scale').addEventListener('input', function (ev) {
      var pct = clamp(ev.target.value, 75, 150);
      $('lbl-hud-scale').textContent = pct + '%';
      state.config.popup_scale = Number((pct / 100).toFixed(2));
      updateHudPreview();
      queueConfigPatch({ popup_scale: state.config.popup_scale }, false);
    });
    $('sld-hud-font').addEventListener('input', function (ev) {
      var pt = clamp(ev.target.value, 8, 16);
      $('lbl-hud-font').textContent = pt + ' pt';
      state.config.popup_font_size = pt;
      updateHudPreview();
      queueConfigPatch({ popup_font_size: pt }, false);
    });
    qsa('.hud-corner-dot[data-corner]').forEach(function (dot) {
      dot.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var corner = dot.getAttribute('data-corner');
        if (CORNER_OPTIONS.indexOf(corner) !== -1) {
          queueConfigPatch({ popup_corner: corner }, false);
          updateHudPreview();
        }
      });
    });
    $('hud-monitor-box').addEventListener('click', function (ev) {
      var rect = ev.currentTarget.getBoundingClientRect();
      var isRight = (ev.clientX - rect.left) >= rect.width / 2;
      var isBottom = (ev.clientY - rect.top) >= rect.height / 2;
      var corner = (isBottom ? 'bottom' : 'top') + '-' + (isRight ? 'right' : 'left');
      queueConfigPatch({ popup_corner: corner }, false);
      updateHudPreview();
    });
    $('btn-hud-test').addEventListener('click', function () {
      flushConfigPatch();
      callApi('trigger_test_alert', []);
      showToast('Тест сигнала отправлен', 'ok');
    });

    // Page 7: System
    bindToggle('tog-only-java', 'only_when_java_running');
    bindToggle('tog-min-tray', 'minimize_to_tray');
    bindToggle('tog-auto-rules-db', 'auto_update_rules_db');

    function bindPathRow(kind, inpId, pickId, autoId, cfgKey) {
      $(inpId).addEventListener('change', function (ev) {
        var patch = {};
        patch[cfgKey] = ev.target.value.trim();
        queueConfigPatch(patch, true);
      });
      $(pickId).addEventListener('click', function () {
        callApi('pick_file', [kind]).then(function (res) {
          if (res && res.ok && !res.cancelled && res.path) {
            $(inpId).value = res.path;
            state.config[cfgKey] = res.path;
            showToast('Путь обновлён', 'ok');
          }
        });
      });
      $(autoId).addEventListener('click', function () {
        callApi('auto_detect_path', [kind]).then(function (res) {
          if (res && res.ok) {
            $(inpId).value = res.path || '';
            state.config[cfgKey] = res.path || '';
            showToast(res.path ? 'Путь найден автоматически' : 'Автоопределение включено', 'ok');
          }
        });
      });
    }

    bindPathRow('launcher', 'inp-path-launcher', 'btn-pick-launcher', 'btn-auto-launcher', 'mcskill_exe_path');
    bindPathRow('clients', 'inp-path-clients', 'btn-pick-clients', 'btn-auto-clients', 'clients_dir');
    bindPathRow('log', 'inp-path-log', 'btn-pick-log', 'btn-auto-log', 'custom_log_path');

    $('btn-open-data').addEventListener('click', function () {
      callApi('open_data_dir', []);
    });
    $('btn-open-log').addEventListener('click', function () {
      callApi('open_log_file', []);
    });
    $('btn-update-app').addEventListener('click', function () {
      callApi('check_or_install_update', []);
    });
    $('btn-update-rules').addEventListener('click', function () {
      callApi('sync_rules_db', [true]);
    });
  }

  function refreshSelectedRuleDetectorStrip() {
    if (state.selectedRuleHit) {
      selectRuleHit(state.selectedRuleHit);
    }
  }

  /* ---------------------------------------------------------------------- */
  /* Bootstrap                                                              */
  /* ---------------------------------------------------------------------- */
  function applyBootstrap(data) {
    if (!data) return;
    state.appName = data.app_name || 'McSkillTrigger';
    state.appVersion = data.app_version || '1.0.5';
    state.config = data.config && typeof data.config === 'object' ? data.config : {};
    state.invalidRegex = Array.isArray(data.invalid_regex) ? data.invalid_regex : [];
    state.runtime = data.runtime || state.runtime;
    state.stats = data.stats || { total: 0, violations: 0 };
    state.history = Array.isArray(data.history) ? data.history : [];
    state.packStatus = data.pack_status || {};
    state.rulesMeta = data.rules_meta || {};
    state.activeCooldowns = Array.isArray(data.active_cooldowns) ? data.active_cooldowns : [];
    state.soundPresets = Array.isArray(data.sound_presets) ? data.sound_presets : [];
    state.paused = !!data.paused;
    state.updateStatus = data.update_status || {};

    syncControlsFromConfig();
    renderRuntimeAndPause();
    renderJournalStats();
    renderJournalList();
    renderJournalActionBar();
    renderPackStatus();
    renderRulesMetaHeader();
    renderWarpCooldowns();
    renderUpdateStatus();
    runRulesSearch();

    if (state.mode === 'mock' && !state.cooldownTickTimer) {
      state.cooldownTickTimer = window.setInterval(function () {
        if (!mockStore || !mockStore.active_cooldowns.length) return;
        mockStore.active_cooldowns = mockStore.active_cooldowns
          .map(function (c) {
            return {
              sender: c.sender,
              warp: c.warp,
              remaining_sec: Math.max(0, c.remaining_sec - 1),
              cooldown_min: c.cooldown_min
            };
          })
          .filter(function (c) { return c.remaining_sec > 0; });
        state.activeCooldowns = mockStore.active_cooldowns.slice();
        if (state.activePage === 'detector') renderWarpCooldowns();
      }, 1000);
    }
  }

  function startLiveMode() {
    if (!window.pywebview || !window.pywebview.api) return;
    if (state.mode === 'live' && state.ready) return;
    state.mode = 'live';
    state.api = window.pywebview.api;
    if (state.cooldownTickTimer) {
      window.clearInterval(state.cooldownTickTimer);
      state.cooldownTickTimer = null;
    }
    callApi('get_bootstrap', []).then(function (boot) {
      applyBootstrap(boot);
      state.ready = true;
      return callApi('mark_ready', []);
    });
  }

  function startMockMode() {
    if (state.mode === 'live' && state.ready) return;
    state.mode = 'mock';
    mockStore = createMockData();
    callApi('get_bootstrap', []).then(function (boot) {
      applyBootstrap(boot);
      state.ready = true;
    });
  }

  function init() {
    if (window.Icons && typeof window.Icons.hydrate === 'function') {
      window.Icons.hydrate(document);
    }
    alignSliderBounds();
    bindEvents();

    if (window.__MCSKILL_MOCK__) {
      startMockMode();
      return;
    }

    if (window.pywebview && window.pywebview.api) {
      startLiveMode();
      return;
    }

    window.addEventListener('pywebviewready', function () {
      startLiveMode();
    });

    window.setTimeout(function () {
      if (!state.ready && !(window.pywebview && window.pywebview.api)) {
        startMockMode();
      }
    }, 350);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
