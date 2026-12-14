import fs from "node:fs/promises";
import { FileBlob, SpreadsheetFile } from "file:///C:/Program%20Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1123-915-0_26.1123.915.0_x64__3k8sg7r9htsxt/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs";

const paths = {
  scores: "C:/Users/Erarys/Desktop/Баллы студентов 11.12 — для тьюторов.xlsx",
  students: "C:/Users/Erarys/Desktop/Студенты Русский язык.xlsx",
  rk: "C:/Users/Erarys/Desktop/Студенты и баллы РК (отдельная строка на запись оценки) (5).xlsx",
};

const outputDir = "C:/Users/Erarys/Desktop/edx-platform/outputs/student_scores_20261211";

async function load(path) {
  return SpreadsheetFile.importXlsx(await FileBlob.load(path));
}

async function inspectBooks() {
  await fs.mkdir(outputDir, { recursive: true });
  for (const [key, path] of Object.entries(paths)) {
    const workbook = await load(path);
    const overview = await workbook.inspect({
      kind: "workbook,sheet,table",
      maxChars: 12000,
      tableMaxRows: 12,
      tableMaxCols: 24,
      tableMaxCellChars: 120,
    });
    console.log(`=== ${key} ===`);
    console.log(overview.ndjson);

    for (const sheet of workbook.worksheets.items) {
      const used = sheet.getUsedRange();
      if (!used) continue;
      const address = used.address ?? used.getAddress?.() ?? "A1:Z50";
      const preview = await workbook.render({
        sheetName: sheet.name,
        range: address,
        scale: 1,
        format: "png",
      });
      const safe = sheet.name.replace(/[\\/:*?"<>|]/g, "_");
      await fs.writeFile(`${outputDir}/${key}_${safe}.png`, new Uint8Array(await preview.arrayBuffer()));
    }
  }
}

function normalized(value) {
  return String(value ?? "").trim().toLowerCase();
}

function countBy(rows, index) {
  const map = new Map();
  for (const row of rows) {
    const key = normalized(row[index]);
    if (!key) continue;
    map.set(key, (map.get(key) ?? 0) + 1);
  }
  return map;
}

async function analyzeBooks() {
  const scoresBook = await load(paths.scores);
  const studentsBook = await load(paths.students);
  const rkBook = await load(paths.rk);
  const scoresSheet = scoresBook.worksheets.getItemAt(0);
  const studentsSheet = studentsBook.worksheets.getItemAt(0);
  const rkSheet = rkBook.worksheets.getItemAt(0);
  const scores = scoresSheet.getUsedRange().values;
  const students = studentsSheet.getUsedRange().values;
  const rk = rkSheet.getUsedRange().values;
  const scoreRows = scores.slice(1);
  const studentRows = students.slice(1);
  const rkRows = rk.slice(1);
  const studentLoginCounts = countBy(studentRows, 4);
  const studentIdCounts = countBy(studentRows, 0);
  const rkIdCounts = countBy(rkRows, 0);
  const studentByLogin = new Map(studentRows.map((row) => [normalized(row[4]), row]));
  const rkById = new Map();
  for (const row of rkRows) {
    const key = normalized(row[0]);
    if (!rkById.has(key)) rkById.set(key, []);
    rkById.get(key).push(row);
  }
  let loginMatched = 0;
  let idMatched = 0;
  let targetDuplicates = 0;
  const targetLoginCounts = countBy(scoreRows, 0);
  const samples = [];
  for (const row of scoreRows) {
    const login = normalized(row[0]);
    if ((targetLoginCounts.get(login) ?? 0) > 1) targetDuplicates++;
    const student = studentByLogin.get(login);
    if (student) loginMatched++;
    const linked = student ? rkById.get(normalized(student[0])) ?? [] : [];
    if (linked.length) idMatched++;
    if (samples.length < 30 && (linked.length || row.some((v, i) => i > 1 && v !== null && v !== "" && v !== 0))) {
      samples.push({ target: row, student, rk: linked.slice(0, 5), rkCount: linked.length });
    }
  }
  const stats = {
    headers: { scores: scores[0], students: students[0], rk: rk[0] },
    rowCounts: { scores: scoreRows.length, students: studentRows.length, rk: rkRows.length },
    targetNonBlankByColumn: scores[0].map((_, i) => scoreRows.filter((r) => r[i] !== null && r[i] !== "").length),
    targetNonZeroByColumn: scores[0].map((_, i) => scoreRows.filter((r) => typeof r[i] === "number" && r[i] !== 0).length),
    targetValuesFrequenciesF: [...countBy(scoreRows, 5).entries()].sort((a, b) => Number(a[0]) - Number(b[0])).slice(0, 50),
    duplicateCounts: {
      targetLoginKeys: [...targetLoginCounts.values()].filter((n) => n > 1).length,
      studentLoginKeys: [...studentLoginCounts.values()].filter((n) => n > 1).length,
      studentIdKeys: [...studentIdCounts.values()].filter((n) => n > 1).length,
      rkIdKeys: [...rkIdCounts.values()].filter((n) => n > 1).length,
      maxRkRowsPerStudent: Math.max(...rkIdCounts.values()),
    },
    coverage: { loginMatched, idMatched, targetDuplicates },
    samples,
  };
  console.log(JSON.stringify(stats, null, 2));
  console.log("FORMULAS", JSON.stringify(scoresSheet.getRange("A1:F40").formulas, null, 2));
}

async function fillScoresWorkbook() {
  await fs.mkdir(outputDir, { recursive: true });
  const scoresBook = await load(paths.scores);
  const studentsBook = await load(paths.students);
  const rkBook = await load(paths.rk);
  const scoresSheet = scoresBook.worksheets.getItemAt(0);
  const studentsSheet = studentsBook.worksheets.getItemAt(0);
  const rkSheet = rkBook.worksheets.getItemAt(0);
  const scores = scoresSheet.getUsedRange().values;
  const students = studentsSheet.getUsedRange().values;
  const rk = rkSheet.getUsedRange().values;
  const studentByLogin = new Map(students.slice(1).map((row) => [normalized(row[4]), row]));
  const rkById = new Map(rk.slice(1).map((row) => [normalized(row[0]), row]));
  const beforeScoreValues = scoresSheet.getRange(`E2:F${scores.length}`).values;
  const beforeScoreFormulas = scoresSheet.getRange(`E2:F${scores.length}`).formulas;
  const filled = [];
  const unmatched = [];

  for (let i = 1; i < scores.length; i++) {
    const row = scores[i];
    const login = normalized(row[0]);
    const student = studentByLogin.get(login);
    const rkRow = student ? rkById.get(normalized(student[0])) : undefined;
    if (student && rkRow) {
      filled.push([rkRow[1], rkRow[3], rkRow[2]]);
    } else {
      filled.push([row[1], row[2], row[3]]);
      unmatched.push({ row: i + 1, login: row[0], reason: student ? "students_id отсутствует в РК" : "логин отсутствует в справочнике студентов" });
    }
  }

  scoresSheet.getRange(`B2:D${scores.length}`).values = filled;
  scoresBook.recalculate();

  const outputPath = `${outputDir}/Баллы студентов 11.12 — заполнено.xlsx`;
  const output = await SpreadsheetFile.exportXlsx(scoresBook);
  await output.save(outputPath);

  const finalBook = await load(outputPath);
  const finalSheet = finalBook.worksheets.getItemAt(0);
  const finalRows = finalSheet.getUsedRange().values;
  const afterScoreValues = finalSheet.getRange(`E2:F${finalRows.length}`).values;
  const afterScoreFormulas = finalSheet.getRange(`E2:F${finalRows.length}`).formulas;
  const changedScoreValues = beforeScoreValues.some((row, i) => row.some((v, j) => v !== afterScoreValues[i][j]));
  const changedScoreFormulas = beforeScoreFormulas.some((row, i) => row.some((v, j) => v !== afterScoreFormulas[i][j]));
  const keyCheck = await finalBook.inspect({
    kind: "table",
    range: "Оценки!A1:F20",
    include: "values,formulas",
    tableMaxRows: 20,
    tableMaxCols: 6,
    maxChars: 8000,
  });
  const errorCheck = await finalBook.inspect({
    kind: "match",
    searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",
    options: { useRegex: true, maxResults: 300 },
    summary: "final formula error scan",
    maxChars: 8000,
  });
  const previewRanges = {
    top: "A1:F50",
    middle: "A380:F430",
    bottom: "A756:F805",
  };
  for (const [name, range] of Object.entries(previewRanges)) {
    const preview = await finalBook.render({ sheetName: "Оценки", range, scale: 1.5, format: "png" });
    await fs.writeFile(`${outputDir}/final_${name}.png`, new Uint8Array(await preview.arrayBuffer()));
  }

  console.log(JSON.stringify({
    outputPath,
    filledRows: filled.length - unmatched.length,
    unmatchedRows: unmatched.length,
    unmatched,
    changedScoreValues,
    changedScoreFormulas,
    finalRange: finalSheet.getUsedRange().address ?? "A1:F805",
    finalTableCount: finalSheet.tables.items.length,
    keyCheck: keyCheck.ndjson,
    errorCheck: errorCheck.ndjson,
  }, null, 2));
}

const mode = process.argv[2] ?? "inspect";
if (mode === "inspect") await inspectBooks();
if (mode === "analyze") await analyzeBooks();
if (mode === "fill") await fillScoresWorkbook();
