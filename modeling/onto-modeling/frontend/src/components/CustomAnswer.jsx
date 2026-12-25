// 直接填写即可，不用先点「其他」。已作答和失效卡片只读展示原文。
export function CustomAnswer({ title, value, onChange, multi, hasOptions, placeholder, locked, inputRef, ...props }) {
  if (locked && !value?.trim()) return null;
  const hint = multi ? '可以直接填写回答，也可以补充已选内容' : '以上选项都不合适？请直接填写你的回答';
  return (
    <label className="answer-field">
      <span>{hasOptions ? '自定义回答' : '你的回答'}</span>
      {locked ? <span className="answer-text">{value}</span> : (
        <span className="inp area">
          <textarea {...props} ref={inputRef} rows={2} aria-label={`${title} · 自定义回答`}
            placeholder={placeholder || (hasOptions ? hint : '请输入你的回答')}
            value={value || ''} onChange={(e) => onChange(e.target.value)} />
        </span>
      )}
    </label>
  );
}
