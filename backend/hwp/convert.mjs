// 표준 입력으로 받은 구형 한글(.hwp) 문서를 검색용 글자로 바꿔 표준 출력에 쓴다.
// connectors/document_parser.py가 자원·권한을 제한해 실행한다. 파일을 읽거나 네트워크를 쓰지 않는다.
import { parse } from 'kordoc';
import { toPlainText } from './plain-text.mjs';

const MAX_INPUT_BYTES = 20_000_000;
const MAX_TEXT_CHARS = 500_000;

try {
  const chunks = [];
  let size = 0;
  for await (const chunk of process.stdin) {
    size += chunk.length;
    if (size > MAX_INPUT_BYTES) throw new Error('Input budget exceeded');
    chunks.push(chunk);
  }
  const data = new Uint8Array(Buffer.concat(chunks));
  const result = await parse(data.buffer);
  if (!result.success || result.fileType !== 'hwp') throw new Error('Unsupported document');
  const text = toPlainText(result.markdown);
  if (text.length > MAX_TEXT_CHARS) throw new Error('Text budget exceeded');
  process.stdout.write(text, () => process.exit(0));
} catch {
  process.exit(1); // 문서 내용이나 라이브러리 오류를 로그에 남기지 않는다.
}
