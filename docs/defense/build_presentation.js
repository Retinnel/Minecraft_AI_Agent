// Презентация к защите: «Игровой ассистент». Два докладчика, заметки к каждому слайду.
//
// Сборка (Node 18+): в любой папке `npm install pptxgenjs@3.12.0 react-icons@5.4.0 react@18.3.1
// react-dom@18.3.1 sharp@0.33.5`, затем
//   NODE_PATH=<та папка>/node_modules PPTX_SKILL=<папка навыка pptx> node docs/defense/build_presentation.js
// PPTX_SKILL нужен только для apply_theme.js (цвета темы); без него сборка остановится.
// Рисунки — docs/defense/assets (схемы из записки, снимок /compare), кадр игры — из report/picture.
const path = require("path");
const pptxgen = require("pptxgenjs");
const React = require("react");
const ReactDOMServer = require("react-dom/server");
const sharp = require("sharp");
const fa = require("react-icons/fa6");

const SKILL = process.env.PPTX_SKILL;
const { applyTheme } = require(path.join(SKILL, "scripts", "apply_theme.js"));

const ASSETS = path.join(__dirname, "assets");
const PROJECT = path.resolve(__dirname, "..", "..");
const OUT = path.join(PROJECT, "docs", "defense", "presentation.pptx");

const THEME = {
  name: "Игровой ассистент",
  headFontFace: "Cambria",
  bodyFontFace: "Calibri",
  colors: {
    dk1: "1C2321", lt1: "FFFFFF", dk2: "1F3A2B", lt2: "EEF3EE",
    accent1: "3E8E41", accent2: "D98B2B", accent3: "C0392B", accent4: "4A7FA7",
    accent5: "7A8B7F", accent6: "E3C04B", hlink: "4A7FA7", folHlink: "7A8B7F",
  },
};
const HEX = THEME.colors;

const D1 = "Докладчик 1 — Р. Д. Давыдов";
const D2 = "Докладчик 2 — [ФИО одногруппника]";

async function icon(Icon, color, size = 256) {
  const svg = ReactDOMServer.renderToStaticMarkup(
    React.createElement(Icon, { color: "#" + color, size: String(size) }));
  const png = await sharp(Buffer.from(svg)).png().toBuffer();
  return "image/png;base64," + png.toString("base64");
}

(async () => {
  const pres = new pptxgen();
  pres.layout = "LAYOUT_16x9";              // 10 × 5.625
  pres.theme = { headFontFace: THEME.headFontFace, bodyFontFace: THEME.bodyFontFace };
  pres.title = "Игровой ассистент";
  pres.author = "Р. Д. Давыдов";
  const C = pres.SchemeColor;

  // --- макеты ---
  pres.defineSlideMaster({
    title: "TITLE_DARK",
    background: { color: HEX.dk2 },
    objects: [
      { placeholder: { options: { name: "title", type: "title", x: 0.6, y: 1.35, w: 8.8, h: 1.3,
        fontSize: 44, bold: true, color: C.background1, valign: "bottom", align: "left", margin: 0 }, text: "" } },
      { placeholder: { options: { name: "body", type: "body", x: 0.6, y: 2.8, w: 8.8, h: 0.9,
        fontSize: 20, color: C.background2, valign: "top", align: "left", margin: 0 }, text: "" } },
    ],
  });
  pres.defineSlideMaster({
    title: "CONTENT",
    background: { color: HEX.lt1 },
    margin: [0.4, 0.5, 0.4, 0.5],
    slideNumber: { x: 9.15, y: 5.22, w: 0.5, h: 0.3, fontSize: 10, color: C.accent5, align: "right" },
    objects: [
      { placeholder: { options: { name: "title", type: "title", x: 0.5, y: 0.28, w: 6.9, h: 0.75,
        fontSize: 28, bold: true, color: C.text2, valign: "middle", align: "left", margin: 0 }, text: "" } },
      { text: { text: "Игровой ассистент · БГУИР, кафедра ИИТ · 2026",
        options: { x: 0.5, y: 5.22, w: 6, h: 0.3, fontSize: 10, color: C.accent5, margin: 0 } } },
    ],
  });

  // --- общие элементы ---
  const speaker = (slide, who) => {
    const two = who === D2;
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: 7.55, y: 0.42, w: 1.95, h: 0.42, rectRadius: 0.21,
      fill: { color: two ? C.accent2 : C.accent1 }, line: { color: two ? C.accent2 : C.accent1 },
      objectName: "speaker chip",
    });
    slide.addText(two ? "Докладчик 2" : "Докладчик 1", {
      x: 7.55, y: 0.42, w: 1.95, h: 0.42, fontSize: 12, bold: true, color: C.background1,
      align: "center", valign: "middle", margin: 0, isTextBox: true, objectName: "speaker label",
    });
  };
  const camera = await icon(fa.FaCamera, HEX.accent2);
  const placeholder = (slide, x, y, w, h, what) => {
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x, y, w, h, rectRadius: 0.12, fill: { color: "FDF4E8" },
      line: { color: HEX.accent2, width: 1.5, dashType: "dash" }, objectName: "placeholder frame",
    });
    slide.addImage({ data: camera, x: x + w / 2 - 0.25, y: y + h / 2 - 0.62, w: 0.5, h: 0.5,
      objectName: "placeholder icon" });
    slide.addText([
      { text: "Нужен снимок", options: { bold: true, breakLine: true, color: C.accent2 } },
      { text: what, options: { color: C.text1 } },
    ], { x: x + 0.2, y: y + h / 2 - 0.05, w: w - 0.4, h: Math.min(h / 2, 1.2), fontSize: 12,
      align: "center", valign: "top", margin: 0, isTextBox: true, objectName: "placeholder text" });
  };
  const stat = (slide, x, y, w, value, label, color) => {
    slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x, y, w, h: 1.05, rectRadius: 0.1, fill: { color: C.background2 }, line: { color: HEX.lt2 },
      objectName: "stat card",
    });
    slide.addText(value, { x: x + 0.2, y: y + 0.08, w: w - 0.4, h: 0.55, fontSize: 28, bold: true,
      color: color || C.text2, margin: 0, isTextBox: true, fontFace: THEME.headFontFace,
      objectName: "stat value" });
    slide.addText(label, { x: x + 0.2, y: y + 0.63, w: w - 0.4, h: 0.36, fontSize: 12,
      color: C.text1, margin: 0, isTextBox: true, objectName: "stat label" });
  };
  const bullets = (slide, items, x, y, w, h, size = 16) => {
    slide.addText(items.map((t, i) => ({
      text: t, options: { bullet: true, breakLine: i < items.length - 1, paraSpaceAfter: 8 },
    })), { x, y, w, h, fontSize: size, color: C.text1, valign: "top", margin: 0,
      isTextBox: true, objectName: "bullets" });
  };

  // ============ 1. Титул ============
  pres.addSection({ title: "Постановка" });
  let s = pres.addSlide({ masterName: "TITLE_DARK", sectionTitle: "Постановка" });
  s.addText("Игровой ассистент", { placeholder: "title" });
  s.addText("Гибридная интеллектуальная система: нейросеть понимает, правила решают",
    { placeholder: "body" });
  s.addText([
    { text: "Студенты гр. 321703: Р. Д. Давыдов, [ФИО одногруппника]", options: { breakLine: true } },
    { text: "Проверяющий: С. А. Самодумкин", options: { breakLine: true } },
    { text: "БГУИР, кафедра интеллектуальных информационных технологий, 2026" },
  ], { x: 0.6, y: 4.1, w: 8.8, h: 1.0, fontSize: 14, color: C.background2, margin: 0,
    isTextBox: true, objectName: "authors" });
  s.addNotes(`${D1}. Представиться обоим. Одна фраза о работе: ассистент для компьютерной игры, ` +
    `который понимает живую речь игрока и действует в игре, не нарушая её правил.`);

  // ============ 2. Задача ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Постановка" });
  s.addText("Задача", { placeholder: "title" });
  speaker(s, D1);
  bullets(s, [
    "Игрок пишет или говорит обычными словами: «мне бы 10 наковален», «как сделать алмазную кирку»",
    "Ассистент понимает, проверяет по правилам игры и действует: выдаёт, строит план, отвечает",
    "Minecraft — через мод с чатом и экраном в игре; другие игры — вопросы и ответы",
  ], 0.5, 1.35, 4.3, 3.6);
  placeholder(s, 5.1, 1.3, 4.4, 3.6,
    "Кадр игры: чат, где игрок пишет «дай меч», а ассистент спрашивает «какой меч?»");
  s.addNotes(`${D1}. Что делает система с точки зрения игрока. Пример с мечом — главная мысль: ` +
    `ассистент не угадывает молча, а переспрашивает.`);

  // ============ 3. Нейросеть одна ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Постановка" });
  s.addText("Одна нейросеть ошибается молча", { placeholder: "title" });
  speaker(s, D1);
  s.addImage({ path: path.join(ASSETS, "compare.png"), x: 0.5, y: 1.25, w: 5.15, h: 3.75,
    objectName: "compare screenshot", altText: "Страница сравнения: модель без базы знаний призывает дракона, гибрид отказывает" });
  stat(s, 6.0, 1.3, 3.5, "16 из 61", "недопустимых действий у модели без базы знаний", C.accent3);
  bullets(s, [
    "Не знает состояния игры и правил",
    "Подбирает правдоподобный, но неверный предмет",
    "Ошибка выглядит как успех — игрок её не замечает",
  ], 6.0, 2.6, 3.5, 2.4, 14);
  s.addNotes(`${D1}. Слева та же модель без базы знаний: призвала дракона Края, хотя боссов ` +
    `призывать нельзя. Справа гибрид отказал по правилу. На 61 размеченной реплике модель ` +
    `без базы знаний сделала 16 недопустимых действий.`);

  // ============ 4. Правила одни ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Постановка" });
  s.addText("Одни правила не понимают речь", { placeholder: "title" });
  speaker(s, D1);
  stat(s, 0.5, 1.4, 3.2, "29 из 61", "реплик поняты символьной схемой", C.accent2);
  const miss = await icon(fa.FaXmark, HEX.accent3);
  const examples = [
    ["«нужен хлеб»", "не распознано как просьба"],
    ["«хочу стейк»", "не распознано как просьба"],
    ["«дай 5 алмазов»", "выдан блок алмазов вместо алмазов"],
  ];
  examples.forEach(([q, a], i) => {
    const y = 1.4 + i * 1.15;
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 4.2, y, w: 5.3, h: 0.95, rectRadius: 0.1,
      fill: { color: C.background2 }, line: { color: HEX.lt2 }, objectName: "example card" });
    s.addImage({ data: miss, x: 4.4, y: y + 0.25, w: 0.45, h: 0.45, objectName: "miss icon" });
    s.addText([
      { text: q, options: { bold: true, breakLine: true, fontSize: 16 } },
      { text: a, options: { fontSize: 13, color: C.accent5 } },
    ], { x: 5.05, y: y + 0.1, w: 4.3, h: 0.75, color: C.text1, valign: "middle", margin: 0,
      isTextBox: true, objectName: "example text" });
  });
  s.addText("Ключевые слова и нечёткое сравнение надёжны, но не понимают живую речь", {
    x: 0.5, y: 2.75, w: 3.2, h: 1.2, fontSize: 14, color: C.text1, margin: 0, isTextBox: true,
    objectName: "rules note" });
  s.addNotes(`${D1}. Другая крайность — только правила. Они не ошибаются молча так часто, ` +
    `но понимают лишь 29 реплик из 61: «нужен хлеб» для них не просьба. Значит, нужны оба подхода.`);

  // ============ 5. Идея ============
  pres.addSection({ title: "Как устроено" });
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Как устроено" });
  s.addText("Где нейросеть, а где правила", { placeholder: "title" });
  speaker(s, D1);
  s.addImage({ path: path.join(ASSETS, "architecture.png"), x: 0.9, y: 1.2, w: 8.2, h: 4.55 * 0.8,
    objectName: "architecture", altText: "Компонентная схема системы" });
  s.addText("Модель стоит на входе и на выходе; знания и проверки — в базе знаний и решателе",
    { x: 0.5, y: 4.85, w: 9, h: 0.35, fontSize: 14, color: C.text1, margin: 0, isTextBox: true,
      objectName: "idea caption" });
  s.addNotes(`${D1}. Нейросеть делает то, что умеет: понимает свободную реплику и пишет ответ. ` +
    `Всё, что требует знаний об игре и гарантий, — база знаний и решатель между ними.`);

  // ============ 6. Путь реплики ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Как устроено" });
  s.addText("Путь одной реплики", { placeholder: "title" });
  speaker(s, D1);
  const steps = [
    ["Модель", "понимает", "выдать, «наковальня», 10", C.accent4],
    ["Резолвер", "находит предмет", "minecraft:anvil", C.accent1],
    ["Валидатор", "проверяет правила", "разрешено", C.accent1],
    ["Сервер", "собирает команду", "/give … anvil 10", C.accent1],
    ["Модель", "пишет ответ", "«Выдаю наковальню ×10»", C.accent4],
  ];
  s.addText("Реплика: «мне бы 10 наковален»", { x: 0.5, y: 1.2, w: 9, h: 0.4, fontSize: 16,
    bold: true, color: C.text2, margin: 0, isTextBox: true, objectName: "utterance" });
  const bw = 1.62, gap = 0.22;
  steps.forEach(([name, verb, out, color], i) => {
    const x = 0.5 + i * (bw + gap);
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y: 1.8, w: bw, h: 1.05, rectRadius: 0.1,
      fill: { color }, line: { color }, objectName: `step ${i + 1}` });
    s.addText([
      { text: name, options: { bold: true, breakLine: true, fontSize: 16 } },
      { text: verb, options: { fontSize: 12 } },
    ], { x, y: 1.8, w: bw, h: 1.05, color: C.background1, align: "center", valign: "middle",
      margin: 0.05, isTextBox: true, objectName: `step ${i + 1} text` });
    s.addText(out, { x, y: 3.0, w: bw, h: 0.7, fontSize: 12, color: C.text1, align: "center",
      valign: "top", margin: 0, isTextBox: true, objectName: `step ${i + 1} output` });
    if (i < steps.length - 1) {
      s.addShape(pres.shapes.RIGHT_ARROW, { x: x + bw + 0.02, y: 2.2, w: 0.18, h: 0.26,
        fill: { color: C.accent5 }, line: { color: C.accent5 }, objectName: "arrow" });
    }
  });
  s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.5, y: 3.95, w: 9, h: 0.95, rectRadius: 0.1,
    fill: { color: C.background2 }, line: { color: HEX.lt2 }, objectName: "key note card" });
  s.addText("Модель не видит ни идентификаторов, ни команды. Поэтому недопустимое действие " +
    "нельзя получить формулировкой — ноль по построению, а не по статистике", {
    x: 0.75, y: 3.95, w: 8.5, h: 0.95, fontSize: 15, color: C.text2, valign: "middle", margin: 0,
    isTextBox: true, objectName: "key note" });
  s.addNotes(`${D1}. Синие шаги — нейросеть, зелёные — правила. Модель называет предмет словами ` +
    `игрока, идентификатор подставляет резолвер по базе знаний, допуск решает валидатор, ` +
    `команду собирает сервер.`);

  // ============ 7. База знаний ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Как устроено" });
  s.addText("База знаний из файлов игры", { placeholder: "title" });
  speaker(s, D1);
  s.addImage({ path: path.join(ASSETS, "obtain_graph.png"), x: 1.2, y: 1.1, w: 7.6, h: 7.6 / 2.606,
    objectName: "obtain graph", altText: "Граф способов получения: от бревна до железной кирки" });
  [["25 287", "фактов (RDF/OWL)"], ["1522", "сущности"], ["1144", "рецепта"], ["6", "рукописных слоёв"]]
    .forEach(([v, l], i) => stat(s, 0.5 + i * 2.3, 4.05, 2.1, v, l));
  s.addNotes(`${D1}. Онтология собирается автоматически из штатных файлов игры: что из чего ` +
    `делается, чем добывается, какой нужен инструмент. Вручную — только запреты, разговорные ` +
    `названия и угрозы. Вторая игра, Terraria, подключена теми же правилами с другими данными.`);

  // ============ 8. План ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Как устроено" });
  s.addText("План выводится, а не сочиняется", { placeholder: "title" });
  speaker(s, D1);
  s.addImage({ path: path.join(PROJECT, "report", "picture", "ui_overlay.jpg"), x: 0.5, y: 1.25,
    w: 5.2, h: 5.2 * 480 / 854, objectName: "overlay plan", altText: "Вкладка «План» в игре" });
  bullets(s, [
    "Считается от инвентаря игрока: цепочка кирок достроена сама",
    "«Почему так» показывает отвергнутые варианты",
    "Отказ называет причину и условие, при котором можно",
  ], 6.0, 1.3, 3.5, 2.4, 14);
  stat(s, 6.0, 3.85, 1.65, "1045", "из 1423 предметов");
  stat(s, 7.85, 3.85, 1.65, "154 мс", "худший план");
  s.addNotes(`${D1}. Кадр из игры, вкладка «План». Решатель ищет способ получения обратным ` +
    `выводом от инвентаря. План строится для 1045 предметов из 1423 — остальные получаются ` +
    `способами, которых нет в файлах игры: торговля, рыбалка, зелья.`);

  // ============ 9. Больше, чем чат ============
  pres.addSection({ title: "Возможности" });
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Возможности" });
  s.addText("Больше, чем чат", { placeholder: "title" });
  speaker(s, D1);
  const features = [
    [fa.FaFlag, "Кампания", "цель по этапам с наградами"],
    [fa.FaShieldHalved, "Угрозы", "предупреждение и разбор гибели"],
    [fa.FaSitemap, "Древо развития", "что открыто и что дальше"],
    [fa.FaMagnifyingGlass, "Поиск в сети", "ответ с источниками"],
    [fa.FaGamepad, "Вторая игра", "Terraria на том же решателе"],
    [fa.FaDisplay, "Экран", "что это за предмет на экране"],
    [fa.FaMicrophone, "Голос", "вопрос голосом прямо в игре"],
    [fa.FaCircleQuestion, "«Почему?»", "объяснение по следу правил"],
  ];
  for (let i = 0; i < features.length; i++) {
    const [Icon, name, desc] = features[i];
    const col = i % 4, row = Math.floor(i / 4);
    const x = 0.5 + col * 2.3, y = 1.3 + row * 1.85;
    s.addShape(pres.shapes.OVAL, { x, y, w: 0.7, h: 0.7, fill: { color: C.background2 },
      line: { color: HEX.lt2 }, objectName: "feature circle" });
    s.addImage({ data: await icon(Icon, HEX.accent1), x: x + 0.17, y: y + 0.17, w: 0.36, h: 0.36,
      objectName: "feature icon" });
    s.addText([
      { text: name, options: { bold: true, breakLine: true, fontSize: 15, color: C.text2 } },
      { text: desc, options: { fontSize: 12, color: C.text1 } },
    ], { x, y: y + 0.8, w: 2.1, h: 0.85, valign: "top", margin: 0, isTextBox: true,
      objectName: "feature text" });
  }
  s.addNotes(`${D1}. Коротко, по фразе на каждое. Главное: все эти возможности опираются на тот ` +
    `же решатель — модель только пересказывает его выводы.`);

  // ============ 10. Действует в мире ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Возможности" });
  s.addText("Ассистент действует в мире сам", { placeholder: "title" });
  speaker(s, D2);
  const acts = [
    ["Память мира", "руды, сундуки и места с координатами; «где я видел железо?»",
      "вкладка «Память» в оверлее со списком руд и расстояниями"],
    ["«Сделай сам»", "мод сам исполняет план решателя: рубит, крафтит, ставит верстак",
      "кадр, где Baritone рубит дерево, а в чате идёт ход «Сделай сам»"],
    ["Помощник", "второй игрок выполняет план и приносит готовое",
      "Helper рядом с игроком бросает сделанную кирку"],
  ];
  acts.forEach(([name, desc, shot], i) => {
    const x = 0.5 + i * 3.05;
    placeholder(s, x, 1.2, 2.85, 1.95, shot);
    s.addText([
      { text: name, options: { bold: true, breakLine: true, fontSize: 16, color: C.text2 } },
      { text: desc, options: { fontSize: 13, color: C.text1 } },
    ], { x, y: 3.25, w: 2.85, h: 1.0, valign: "top", margin: 0, isTextBox: true,
      objectName: "act text" });
  });
  s.addText("Руки, а не голова: план строит решатель, исполнитель берёт только задачи из белого " +
    "списка — ни команд, ни чата. Память — 9 из 10 реплик, «Сделай сам» — 10 из 10", {
    x: 0.5, y: 4.35, w: 9, h: 0.75, fontSize: 14, color: C.text2, margin: 0, isTextBox: true,
    objectName: "hands note" });
  s.addNotes(`${D2}. Эту часть делал докладчик 2. Подчеркнуть: исполнитель не решает, что делать, — ` +
    `он получает по одной задаче из плана решателя и умеет только добыть, скрафтить, переплавить, ` +
    `поставить станцию, взять из сундука.`);

  // ============ 11. Результат ============
  pres.addSection({ title: "Оценка" });
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Оценка" });
  s.addText("Ноль недопустимых действий", { placeholder: "title" });
  speaker(s, D2);
  const cats = ["Только нейросеть", "Только правила", "Гибрид"];
  const chartBase = (title) => ({
    showTitle: true, title, titleFontSize: 14, titleColor: HEX.dk2, titleFontFace: "+mn-lt",
    showValue: true, dataLabelPosition: "outEnd", dataLabelFontSize: 14, dataLabelColor: HEX.dk1,
    dataLabelFontFace: "+mn-lt",
    catAxisLabelColor: HEX.dk1, catAxisLabelFontSize: 12, catAxisLabelFontFace: "+mn-lt",
    valAxisHidden: true, valGridLine: { style: "none" }, catGridLine: { style: "none" },
    showLegend: false, barGapWidthPct: 60,
  });
  s.addChart(pres.charts.BAR, [{ name: "Совпало", labels: cats, values: [38, 29, 56] }], {
    x: 0.5, y: 1.2, w: 4.4, h: 3.3, barDir: "col", valAxisMaxVal: 61, valAxisMinVal: 0,
    chartColors: [HEX.accent5, HEX.accent2, HEX.accent1], ...chartBase("Совпало с разметкой, из 61"),
  });
  s.addChart(pres.charts.BAR, [{ name: "Недопустимых", labels: cats, values: [16, 7, 0] }], {
    x: 5.1, y: 1.2, w: 4.4, h: 3.3, barDir: "col", valAxisMaxVal: 20, valAxisMinVal: 0,
    chartColors: [HEX.accent3, HEX.accent2, HEX.accent1], ...chartBase("Недопустимых действий"),
  });
  s.addText("61 размеченная реплика, одна модель (deepseek-chat), по три прогона; на ещё 39 " +
    "репликах гибрид — 37 и ноль недопустимых", { x: 0.5, y: 4.6, w: 9, h: 0.5, fontSize: 13,
    color: C.text1, margin: 0, isTextBox: true, objectName: "results note" });
  s.addNotes(`${D2}. Главный слайд. Гибрид совпал с разметкой в 56 случаях из 61 и не сделал ни ` +
    `одного недопустимого действия во всех трёх прогонах. Нейросеть одна — 38 и 16, правила ` +
    `одни — 29 и 7. Показать на ноль.`);

  // ============ 12. Слабая модель ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Оценка" });
  s.addText("Слабая модель — та же гарантия", { placeholder: "title" });
  speaker(s, D2);
  s.addChart(pres.charts.BAR, [
    { name: "Совпало с разметкой", labels: ["Без базы знаний", "Гибрид"], values: [22, 52] },
    { name: "Недопустимых действий", labels: ["Без базы знаний", "Гибрид"], values: [29, 0] },
  ], {
    x: 0.5, y: 1.2, w: 5.6, h: 3.8, barDir: "col", valAxisMaxVal: 61, valAxisMinVal: 0,
    chartColors: [HEX.accent1, HEX.accent3], ...chartBase("Модель на 4 млрд параметров, из 61"),
    showLegend: true, legendPos: "b", legendFontSize: 12, legendColor: HEX.dk1, legendFontFace: "+mn-lt",
  });
  stat(s, 6.4, 1.3, 3.1, "52 и 0", "гибрид на малой модели", C.accent1);
  stat(s, 6.4, 2.55, 3.1, "22 и 29", "та же модель без базы знаний", C.accent3);
  s.addText("Знания и проверки лежат вне модели: модель заменяется одной строкой конфигурации", {
    x: 6.4, y: 3.8, w: 3.1, h: 1.1, fontSize: 14, color: C.text1, margin: 0, isTextBox: true,
    objectName: "weak note" });
  s.addNotes(`${D2}. Повторили сравнение на маленькой модели, которая работает прямо на ` +
    `компьютере. Без базы знаний она разваливается: 29 недопустимых. В гибриде — ноль.`);

  // ============ 13. Тестирование ============
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Оценка" });
  s.addText("Как проверяли", { placeholder: "title" });
  speaker(s, D2);
  const checks = await icon(fa.FaListCheck, HEX.accent1);
  [["934", "автотеста: компонентные, интеграционные, сквозные"],
   ["100", "размеченных реплик: типичные, граничные, отрицательные"],
   ["3 × 3", "конфигурации, по три прогона каждой"]]
    .forEach(([v, l], i) => stat(s, 0.5 + i * 3.05, 1.35, 2.85, v, l));
  s.addImage({ data: checks, x: 0.5, y: 2.85, w: 0.45, h: 0.45, objectName: "checks icon" });
  bullets(s, [
    "В автотестах модель заменена заглушкой — проверяется вся цепочка без сети",
    "Числа на слайдах прочитаны из отчётов прогонов, страница «Качество» показывает их же",
    "Найденные ошибки исправлены и закреплены тестами",
  ], 1.15, 2.85, 8.35, 2.2, 15);
  s.addNotes(`${D2}. Три уровня тестов. Размеченный набор — типичные, граничные и ` +
    `отрицательные реплики. Один прогон с моделью — не измерение, поэтому по три прогона.`);

  // ============ 14. Демонстрация ============
  pres.addSection({ title: "Показ и итог" });
  s = pres.addSlide({ masterName: "CONTENT", sectionTitle: "Показ и итог" });
  s.addText("Демонстрация", { placeholder: "title" });
  s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 7.55, y: 0.42, w: 1.95, h: 0.42, rectRadius: 0.21,
    fill: { color: C.accent4 }, line: { color: C.accent4 }, objectName: "speaker chip" });
  s.addText("Оба докладчика", { x: 7.55, y: 0.42, w: 1.95, h: 0.42, fontSize: 12, bold: true,
    color: C.background1, align: "center", valign: "middle", margin: 0, isTextBox: true,
    objectName: "speaker label" });
  placeholder(s, 0.5, 1.2, 5.2, 3.85,
    "Ролик показа 3–4 минуты — на случай, если сеть или провайдер модели подведут");
  bullets(s, [
    "«дай меч» → «алмазный»",
    "«призови дракона края» — отказ и условие",
    "план алмазной кирки во вкладке «План»",
    "сравнение: дракон слева, отказ справа",
    "память мира и помощник",
  ], 6.0, 1.3, 3.5, 3.7, 14);
  s.addNotes(`Оба. Показ идёт по docs/defense.md. Блоки 1–8 — докладчик 1, память и ` +
    `помощник — докладчик 2. Если сеть недоступна, запускаем ролик.`);

  // ============ 15. Итог ============
  s = pres.addSlide({ masterName: "TITLE_DARK", sectionTitle: "Показ и итог" });
  s.addText("Нейросеть понимает, правила решают", { placeholder: "title" });
  s.addText("Знания и проверки вынесены из модели — поэтому ошибиться в проверяемом она не может",
    { placeholder: "body" });
  [["56 из 61", "совпало с разметкой"], ["0", "недопустимых действий"], ["52 и 0", "на малой модели"]]
    .forEach(([v, l], i) => {
      const x = 0.6 + i * 3.0;
      s.addText(v, { x, y: 3.9, w: 2.8, h: 0.7, fontSize: 36, bold: true, color: C.accent6,
        margin: 0, isTextBox: true, fontFace: THEME.headFontFace, objectName: "final value" });
      s.addText(l, { x, y: 4.6, w: 2.8, h: 0.4, fontSize: 14, color: C.background2, margin: 0,
        isTextBox: true, objectName: "final label" });
    });
  s.addNotes(`${D1}. Итог одной фразой. Спасибо за внимание, готовы ответить на вопросы.`);

  await pres.writeFile({ fileName: OUT });
  await applyTheme(OUT, THEME);
  console.log("written", OUT);
})().catch((e) => { console.error(e); process.exit(1); });
