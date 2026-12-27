import assert from 'node:assert/strict';
import test from 'node:test';
import { toPlainText } from './plain-text.mjs';

test('표는 한 줄에 한 행, 칸은 탭으로 바뀐다', () => {
  assert.equal(toPlainText('| 항목 | 한도 |\n| --- | --- |\n| 식비 | A \\| B |'), '항목\t한도\n식비\tA | B');
  assert.equal(
    toPlainText('<table>\n<tr><th colspan="2">활용<br>데이터</th></tr>\n<tr><td>필수</td><td></td><td>1 &lt; 2 &amp;amp;</td></tr>\n</table>'),
    '활용 데이터\n필수\t1 < 2 &amp;',
  );
});

test('마크다운 표시는 빼고 글은 그대로 둔다', () => {
  assert.equal(toPlainText('## **[서식 4]**\n\n\n\n\\* 분량 2\\~3장\n값 <미정>'), '[서식 4]\n\n* 분량 2~3장\n값 <미정>');
});

test('칸 안에 든 표도 행과 칸이 살아 있고 태그가 남지 않는다', () => {
  const inner = '<table><tr><td>이름</td><td>연락처</td></tr><tr><td>홍길동</td><td>없음</td></tr></table>';
  const text = toPlainText(`앞\n<table><tr><th>동의서</th></tr><tr><td>수집 항목<br>${inner}<br>끝</td></tr></table>\n뒤`);
  assert.equal(text.replace(/\n+/g, '\n').replace(/ *\n */g, '\n'), '앞\n동의서\n수집 항목\n이름\t연락처\n홍길동\t없음\n끝\n뒤');
});
