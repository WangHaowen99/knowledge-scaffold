// An image's recognition results under its preview (contract 9.3, renderer image_info): DA's 「图像内容描述」 and
// 「OCR 提取文字」 cards. OCR text up to 300 characters is shown open, longer text starts folded (as in DA).
import { Camera, ChevronDown, ChevronUp, Copy, FileText } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import { useToast } from './toast';
import { Button } from './ui';

export interface ImageInfoData {
  description?: string;
  ocr_text?: string;
  ocr_status?: string;
  width?: number;
  height?: number;
  exif?: Record<string, unknown>;
}

const OPEN_UP_TO = 300;

const OCR_STATUS: Record<string, string> = {
  empty: '未提取到可用文字。',
  failed: '文字识别未成功，可检查解析配置后重新解析。',
  discarded: 'OCR 结果不可信，已丢弃。',
};

/** EXIF facts worth a line: capture time, camera and position. */
function exifLine(exif: Record<string, unknown> | undefined): string {
  if (!exif) return '';
  const camera = [exif.make, exif.model].filter((v) => typeof v === 'string' && v).join(' ');
  const gps = exif.gps as { lat?: number; lng?: number } | undefined;
  const place = gps && typeof gps.lat === 'number' && typeof gps.lng === 'number' ? `${gps.lat.toFixed(5)}, ${gps.lng.toFixed(5)}` : '';
  return [typeof exif.dateTime === 'string' ? exif.dateTime : '', camera, place].filter(Boolean).join(' · ');
}

export default function ImageInfo({ data }: { data: ImageInfoData }) {
  const notify = useToast();
  const ocr = data.ocr_text ?? '';
  const [open, setOpen] = useState(ocr.length <= OPEN_UP_TO);
  useEffect(() => setOpen(ocr.length <= OPEN_UP_TO), [ocr]);
  const ocrId = useId();
  const size = data.width && data.height ? `${data.width} × ${data.height}` : '';
  const facts = [size, exifLine(data.exif)].filter(Boolean).join(' · ');

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(ocr);
      notify('OCR 文字已复制');
    } catch {
      notify('复制失败，请手动选择文字复制', true);
    }
  };

  return (
    <div className="image-info">
      {facts ? <div className="image-info-facts muted">{facts}</div> : null}
      {data.description ? (
        <section className="image-info-card" aria-label="图像内容描述">
          <div className="image-info-head">
            <strong>
              <Camera size={15} aria-hidden="true" />
              图像内容描述
            </strong>
          </div>
          <p className="image-info-text">{data.description}</p>
        </section>
      ) : null}
      <section className="image-info-card" aria-label="OCR 提取文字">
        <div className="image-info-head">
          <strong>
            <FileText size={15} aria-hidden="true" />
            OCR 提取文字
          </strong>
          {ocr ? (
            <>
              <span className="muted image-info-count">{ocr.length} 字符</span>
              <span className="image-info-actions">
                <Button size="sm" icon={<Copy size={13} aria-hidden="true" />} onClick={() => void copy()}>
                  复制文字
                </Button>
                <Button
                  size="sm"
                  aria-expanded={open}
                  aria-controls={ocrId}
                  icon={open ? <ChevronUp size={13} aria-hidden="true" /> : <ChevronDown size={13} aria-hidden="true" />}
                  onClick={() => setOpen(!open)}
                >
                  {open ? '收起' : '展开'}
                </Button>
              </span>
            </>
          ) : null}
        </div>
        {ocr ? (
          <pre id={ocrId} className="image-info-ocr" hidden={!open}>
            {ocr}
          </pre>
        ) : (
          <p className="image-info-text muted">{OCR_STATUS[data.ocr_status ?? ''] ?? '暂无可用 OCR 文字。'}</p>
        )}
      </section>
    </div>
  );
}
