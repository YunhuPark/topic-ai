// kordoc의 마크다운(표는 GFM 또는 HTML)을 다른 형식의 추출 결과처럼 한 줄에 한 행, 칸은 탭으로 바꾼다.
const ENTITIES = { '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'", '&nbsp;': ' ', '&amp;': '&' };

const decode = (text) => text.replace(/&(?:lt|gt|quot|#39|nbsp|amp);/g, (entity) => ENTITIES[entity]);
const unescape = (text) => text.replace(/\\([\\`*_{}[\]()#+\-.!~|<>])/g, '$1');
const tabbed = (cells) => cells.map((cell) => cell.trim()).filter(Boolean).join('\t');

// 칸 안에 표가 들어 있는 문서가 있어(신청서 양식 등) 안쪽 표부터 바꾼다.
// 안쪽 표의 행·칸 구분은 바깥 칸의 공백 정리에 지워지지 않게 임시 글자로 둔다.
const INNERMOST_TABLE = /<table[\s>](?:(?!<table[\s>])[\s\S])*?<\/table>/g;
const ROW = '\uE000';
const CELL = '\uE001';

function htmlTable(table) {
  const rows = table.match(/<tr[\s>][\s\S]*?<\/tr>/g) ?? [];
  return rows
    .map((row) => (row.match(/<t[dh][\s>][\s\S]*?<\/t[dh]>/g) ?? [])
      .map((cell) => cell.replace(/<br\s*\/?>/g, ' ').replace(/<\/?[a-z][^>]*>/gi, '').replace(/\s+/g, ' ').trim())
      .filter(Boolean)
      .join(CELL))
    .filter(Boolean)
    .join(ROW);
}

export function toPlainText(markdown) {
  let text = markdown.replaceAll(ROW, '').replaceAll(CELL, '');
  for (let previous; previous !== text;) {
    previous = text;
    text = text.replace(INNERMOST_TABLE, (table) => ROW + htmlTable(table) + ROW);
  }
  const lines = text.replaceAll(ROW, '\n').replaceAll(CELL, '\t').split('\n');
  return lines
    .filter((line) => !/^\|(?:\s*:?-+:?\s*\|)+\s*$/.test(line))
    .map((line) => {
      const row = /^\|(.*)\|\s*$/.exec(line);
      const plain = row ? tabbed(row[1].split(/(?<!\\)\|/)) : line.replace(/^#{1,6}\s+/, '').replace(/\*\*(.+?)\*\*/g, '$1');
      return decode(unescape(plain)).trimEnd();
    })
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}
