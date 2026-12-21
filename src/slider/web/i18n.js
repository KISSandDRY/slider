// Lightweight client-side i18n & RTL helper with built-in multi-language bundles.

export const RTL_LOCALES = new Set(["ar", "he"]);

export const SUPPORTED_LOCALES = [
  { code: "en", label: "English" },
  { code: "es", label: "Español" },
  { code: "de", label: "Deutsch" },
  { code: "fr", label: "Français" },
  { code: "uk", label: "Українська" },
  { code: "ar", label: "العربية (RTL)" },
  { code: "he", label: "עברית (RTL)" },
];

const RTL_CHAR_RE = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/;

export const MESSAGES = {
  en: {
    settings: "Settings",
    theme: "Theme",
    theme_dark: "Dark",
    theme_light: "Light",
    theme_system: "System",
    language: "Language",
    live_qa: "Live Q&A",
    ask_question: "Ask a question…",
    send: "Send",
    rehearsal: "Rehearsal",
    slides_notes: "Slides & Notes",
    all_slides: "All Slides",
    notes: "Notes",
    laser: "Laser",
    draw: "Draw",
    black_screen: "Black",
    next: "Next",
    prev: "Prev",
    request_control: "Request Control",
    cancel_request: "Cancel Request",
    pass_control: "Pass Control",
    next_speaker: "Next Speaker",
    test_connection: "Test Connection",
    connection_ok: "Connection healthy",
    freeze_during_qa: "Freeze timer during Q&A",
    wrap_up: "Wrap up soon!",
    overtime: "Overtime",
    privacy_guard: "Privacy Guard",
    mute_desktop_audio: "Mute Desktop Audio",
    do_not_disturb: "Do-Not-Disturb",
    sort_votes: "Top Voted",
    sort_newest: "Newest",
    all_tags: "All Topics",
    anonymous_mods: "Anonymous to Mods",
    confidence_monitor: "Confidence Monitor",
    captions_notes: "Captions & Notes",
    view_only_qa: "Viewer mode · Q&A & Reactions active",
    moderator_mode: "Moderator · Q&A & Paint triage",
    offline_banner: "Server unreachable — reconnecting…",
    retry: "Retry",
  },
  es: {
    settings: "Ajustes",
    theme: "Tema",
    theme_dark: "Oscuro",
    theme_light: "Claro",
    theme_system: "Sistema",
    language: "Idioma",
    live_qa: "Preguntas en vivo",
    ask_question: "Haz una pregunta…",
    send: "Enviar",
    rehearsal: "Ensayo",
    slides_notes: "Diapositivas y notas",
    all_slides: "Diapositivas",
    notes: "Notas",
    laser: "Láser",
    draw: "Dibujar",
    black_screen: "Negro",
    next: "Siguiente",
    prev: "Anterior",
    request_control: "Pedir control",
    cancel_request: "Cancelar solicitud",
    pass_control: "Pasar control",
    next_speaker: "Próximo ponente",
    test_connection: "Probar conexión",
    connection_ok: "Conexión estable",
    freeze_during_qa: "Pausar reloj en Q&A",
    wrap_up: "¡Hora de cerrar!",
    overtime: "Tiempo extra",
    privacy_guard: "Modo privacidad",
    mute_desktop_audio: "Silenciar audio PC",
    do_not_disturb: "No molestar",
    sort_votes: "Más votadas",
    sort_newest: "Más recientes",
    all_tags: "Todos los temas",
    anonymous_mods: "Anónimo para moderadores",
    confidence_monitor: "Monitor de escenario",
    captions_notes: "Subtítulos y notas",
    view_only_qa: "Modo espectador · Q&A y reacciones activos",
    moderator_mode: "Moderador · Gestión de Q&A y trazos",
    offline_banner: "Servidor inaccesible — reconectando…",
    retry: "Reintentar",
  },
  de: {
    settings: "Einstellungen",
    theme: "Design",
    theme_dark: "Dunkel",
    theme_light: "Hell",
    theme_system: "System",
    language: "Sprache",
    live_qa: "Live-Q&A",
    ask_question: "Frage stellen…",
    send: "Senden",
    rehearsal: "Probe",
    slides_notes: "Folien & Notizen",
    all_slides: "Alle Folien",
    notes: "Notizen",
    laser: "Laser",
    draw: "Zeichnen",
    black_screen: "Schwarz",
    next: "Weiter",
    prev: "Zurück",
    request_control: "Steuerung anfragen",
    cancel_request: "Anfrage abbrechen",
    pass_control: "Übergeben",
    next_speaker: "Nächster Redner",
    test_connection: "Verbindung testen",
    connection_ok: "Verbindung stabil",
    freeze_during_qa: "Timer bei Q&A pausieren",
    wrap_up: "Bitte zum Ende kommen!",
    overtime: "Überzeit",
    privacy_guard: "Datenschutz-Modus",
    mute_desktop_audio: "Systemton stumm",
    do_not_disturb: "Nicht stören",
    sort_votes: "Top-Stimmen",
    sort_newest: "Neueste",
    all_tags: "Alle Themen",
    anonymous_mods: "Anonym für Moderatoren",
    confidence_monitor: "Vertrauensmonitor",
    captions_notes: "Untertitel & Notizen",
    view_only_qa: "Zuschauer · Q&A & Reaktionen aktiv",
    moderator_mode: "Moderator · Q&A & Zeichnungen",
    offline_banner: "Server nicht erreichbar — verbinde neu…",
    retry: "Erneut",
  },
  fr: {
    settings: "Paramètres",
    theme: "Thème",
    theme_dark: "Sombre",
    theme_light: "Clair",
    theme_system: "Système",
    language: "Langue",
    live_qa: "Q&R en direct",
    ask_question: "Poser une question…",
    send: "Envoyer",
    rehearsal: "Répétition",
    slides_notes: "Diapos et notes",
    all_slides: "Diapos",
    notes: "Notes",
    laser: "Laser",
    draw: "Dessiner",
    black_screen: "Noir",
    next: "Suivant",
    prev: "Précédent",
    request_control: "Demander le contrôle",
    cancel_request: "Annuler la demande",
    pass_control: "Passer la main",
    next_speaker: "Orateur suivant",
    test_connection: "Tester la connexion",
    connection_ok: "Connexion stable",
    freeze_during_qa: "Geler pendant Q&R",
    wrap_up: "Pensez à conclure !",
    overtime: "Dépassement",
    privacy_guard: "Mode confidentialité",
    mute_desktop_audio: "Couper le son PC",
    do_not_disturb: "Ne pas déranger",
    sort_votes: "Mieux votées",
    sort_newest: "Plus récentes",
    all_tags: "Tous les sujets",
    anonymous_mods: "Anonyme pour modérateurs",
    confidence_monitor: "Moniteur de scène",
    captions_notes: "Sous-titres et notes",
    view_only_qa: "Spectateur · Q&R et réactions actifs",
    moderator_mode: "Modérateur · Tri Q&R et dessins",
    offline_banner: "Serveur inaccessible — reconnexion…",
    retry: "Réessayer",
  },
  uk: {
    settings: "Налаштування",
    theme: "Тема",
    theme_dark: "Темна",
    theme_light: "Світла",
    theme_system: "Системна",
    language: "Мова",
    live_qa: "Живі питання",
    ask_question: "Поставити питання…",
    send: "Надіслати",
    rehearsal: "Репетиція",
    slides_notes: "Слайди й нотатки",
    all_slides: "Усі слайди",
    notes: "Нотатки",
    laser: "Лазер",
    draw: "Малювати",
    black_screen: "Чорний",
    next: "Далі",
    prev: "Назад",
    request_control: "Запросити керування",
    cancel_request: "Скасувати запит",
    pass_control: "Передати керування",
    next_speaker: "Наступний спікер",
    test_connection: "Перевірити з'єднання",
    connection_ok: "З'єднання стабільне",
    freeze_during_qa: "Пауза таймера під час Q&A",
    wrap_up: "Час завершувати!",
    overtime: "Понад час",
    privacy_guard: "Приватність",
    mute_desktop_audio: "Вимкнути звук ПК",
    do_not_disturb: "Не турбувати",
    sort_votes: "За голосами",
    sort_newest: "Найновіші",
    all_tags: "Усі теми",
    anonymous_mods: "Анонімно для модераторів",
    confidence_monitor: "Сценічний монітор",
    captions_notes: "Субтитри й нотатки",
    view_only_qa: "Глядач · Q&A та реакції активні",
    moderator_mode: "Модератор · Q&A та очищення малюнків",
    offline_banner: "Сервер недоступний — повторне підключення…",
    retry: "Повторити",
  },
  ar: {
    settings: "الإعدادات",
    theme: "المظهر",
    theme_dark: "داكن",
    theme_light: "فاتح",
    theme_system: "النظام",
    language: "اللغة",
    live_qa: "الأسئلة المباشرة",
    ask_question: "اطرح سؤالاً…",
    send: "إرسال",
    rehearsal: "التمرين",
    slides_notes: "الشرائح والملاحظات",
    all_slides: "كل الشرائح",
    notes: "الملاحظات",
    laser: "الليزر",
    draw: "رسم",
    black_screen: "شاشة سوداء",
    next: "التالي",
    prev: "السابق",
    request_control: "طلب التحكم",
    cancel_request: "إلغاء الطلب",
    pass_control: "تمرير التحكم",
    next_speaker: "المتحدث التالي",
    test_connection: "اختبار الاتصال",
    connection_ok: "الاتصال مستقر",
    freeze_during_qa: "تجميد المؤقت أثناء الأسئلة",
    wrap_up: "حان وقت الختام!",
    overtime: "وقت إضافي",
    privacy_guard: "حماية الخصوصية",
    mute_desktop_audio: "كتم صوت الحاسوب",
    do_not_disturb: "عدم الإزعاج",
    sort_votes: "الأعلى تصويتاً",
    sort_newest: "الأحدث",
    all_tags: "كل المواضيع",
    anonymous_mods: "مجهول للمشرفين",
    confidence_monitor: "شاشة المتحدث",
    captions_notes: "الترجمة والملاحظات",
    view_only_qa: "وضع المشاهد · الأسئلة والتفاعلات مفعّلة",
    moderator_mode: "مشرف · إدارة الأسئلة والرسومات",
    offline_banner: "الخادم غير متاح — جارٍ إعادة الاتصال…",
    retry: "إعادة المحاولة",
  },
  he: {
    settings: "הגדרות",
    theme: "ערכת נושא",
    theme_dark: "כהה",
    theme_light: "בהיר",
    theme_system: "מערכת",
    language: "שפה",
    live_qa: "שאלות ותשובות",
    ask_question: "שאל שאלה…",
    send: "שלח",
    rehearsal: "חזרה",
    slides_notes: "שקפים והערות",
    all_slides: "כל השקפים",
    notes: "הערות",
    laser: "לייזר",
    draw: "ציור",
    black_screen: "מסך שחור",
    next: "הבא",
    prev: "הקודם",
    request_control: "בקש שליטה",
    cancel_request: "בטל בקשה",
    pass_control: "העבר שליטה",
    next_speaker: "הדובר הבא",
    test_connection: "בדוק חיבור",
    connection_ok: "החיבור תקין",
    freeze_during_qa: "הקפא שעון בזמן שאלות",
    wrap_up: "הזמן עומד להסתיים!",
    overtime: "חריגת זמן",
    privacy_guard: "מצב פרטיות",
    mute_desktop_audio: "השתק שמע מחשב",
    do_not_disturb: "נא לא להפריע",
    sort_votes: "הכי מוצבעות",
    sort_newest: "החדשות ביותר",
    all_tags: "כל הנושאים",
    anonymous_mods: "אנונימי למנחים",
    confidence_monitor: "מסך במה",
    captions_notes: "כתוביות והערות",
    view_only_qa: "מצב צופה · שאלות ותגובות פעילות",
    moderator_mode: "מנחה · ניהול שאלות וציורים",
    offline_banner: "השרת אינו זמין — מתחבר מחדש…",
    retry: "נסה שוב",
  },
};

const STORAGE_KEY = "slider_lang";
let currentLocale = "en";

export function isRtlLocale(code) {
  return RTL_LOCALES.has(String(code || "").toLowerCase().slice(0, 2));
}

export function isRtlText(text) {
  return RTL_CHAR_RE.test(String(text || ""));
}

export function detectInitialLocale() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved && Object.prototype.hasOwnProperty.call(MESSAGES, saved)) {
      return saved;
    }
  } catch {
    // ignore
  }
  const navLang =
    typeof navigator !== "undefined" && navigator.language
      ? navigator.language.slice(0, 2).toLowerCase()
      : "en";
  return Object.prototype.hasOwnProperty.call(MESSAGES, navLang) ? navLang : "en";
}

export function getLocale() {
  return currentLocale;
}

export function setLocale(code) {
  const norm = String(code || "en").toLowerCase().slice(0, 2);
  currentLocale = Object.prototype.hasOwnProperty.call(MESSAGES, norm) ? norm : "en";
  try {
    localStorage.setItem(STORAGE_KEY, currentLocale);
  } catch {
    // ignore
  }
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = currentLocale;
    document.documentElement.dir = isRtlLocale(currentLocale) ? "rtl" : "ltr";
  }
  applyTranslations(typeof document !== "undefined" ? document : null);
  return currentLocale;
}

export function t(key, fallback = "") {
  const dict = MESSAGES[currentLocale] || MESSAGES.en;
  if (Object.prototype.hasOwnProperty.call(dict, key)) return dict[key];
  if (Object.prototype.hasOwnProperty.call(MESSAGES.en, key)) return MESSAGES.en[key];
  return fallback || key;
}

export function applyTranslations(root) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  for (const el of root.querySelectorAll("[data-i18n]")) {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = t(key, el.textContent);
  }
  for (const el of root.querySelectorAll("[data-i18n-placeholder]")) {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.placeholder = t(key, el.placeholder || "");
  }
  for (const el of root.querySelectorAll("[data-i18n-aria]")) {
    const key = el.getAttribute("data-i18n-aria");
    if (key) el.setAttribute("aria-label", t(key));
  }
}

export function initI18n() {
  return setLocale(detectInitialLocale());
}
