// SelectMenu: 키보드 선택과 화면 경계에 맞춘 목록을 지원하는 공통 드롭다운.
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import './SelectMenu.css';

export type SelectOption = { value: string; label: string };
export default function SelectMenu({ label, value, options, onChange }: {
  label: string; value: string; options: SelectOption[]; onChange: (value: string) => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const search = useRef({ text: '', at: 0 });
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);
  const selected = options.findIndex(option => option.value === value);
  const show = () => { setHighlight(Math.max(0, selected)); setOpen(true); };
  const choose = (index: number) => {
    if (options[index]) onChange(options[index].value);
    setOpen(false); trigger.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!trigger.current?.contains(event.target as Node) && !popup.current?.contains(event.target as Node)) setOpen(false);
    };
    const resize = () => setOpen(false);
    document.addEventListener('pointerdown', outside);
    window.addEventListener('resize', resize);
    return () => {
      document.removeEventListener('pointerdown', outside);
      window.removeEventListener('resize', resize);
    };
  }, [open]);
  useLayoutEffect(() => {
    if (!open || !trigger.current || !popup.current) return;
    const position = () => {
    if (!trigger.current || !popup.current) return;
    const box = trigger.current.getBoundingClientRect();
    const width = Math.min(Math.max(box.width, 220), window.innerWidth - 16);
    const below = window.innerHeight - box.bottom - 12;
    const above = box.top - 12;
    const upward = below < 200 && above > below;
    const height = Math.max(60, Math.min(320, upward ? above : below));
    const el = popup.current;
    el.style.setProperty('--select-left', `${Math.max(8, Math.min(box.left, window.innerWidth - width - 8))}px`);
    el.style.setProperty('--select-width', `${width}px`);
    el.style.setProperty('--select-height', `${height}px`);
    el.style.setProperty('--select-top', upward ? 'auto' : `${box.bottom + 6}px`);
    el.style.setProperty('--select-bottom', upward ? `${window.innerHeight - box.top + 6}px` : 'auto');
    };
    position();
    document.addEventListener('scroll', position, true);
    return () => document.removeEventListener('scroll', position, true);
  }, [open]);
  useLayoutEffect(() => {
    if (!open || !popup.current) return;
    const item = popup.current.querySelector<HTMLElement>(`[data-index="${highlight}"]`);
    if (item) {
      const list = popup.current;
      if (item.offsetTop < list.scrollTop) list.scrollTop = item.offsetTop;
      if (item.offsetTop + item.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = item.offsetTop + item.offsetHeight - list.clientHeight;
    }
  }, [highlight, open]);
  return <>
    <button type="button" ref={trigger} className="select-menu-trigger" role="combobox" aria-label={label}
      aria-expanded={open} aria-haspopup="listbox" aria-controls={open ? id : undefined}
      aria-activedescendant={open && options[highlight] ? `${id}-${highlight}` : undefined}
      data-value={value} onClick={() => open ? setOpen(false) : show()}
      onBlur={event => { if (!popup.current?.contains(event.relatedTarget as Node)) setOpen(false); }}
      onKeyDown={event => {
        if (event.key === 'Escape' || event.key === 'Tab') { setOpen(false); if (event.key === 'Escape') event.preventDefault(); return; }
        if (['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter', ' '].includes(event.key)) {
          event.preventDefault();
          if (!open) { show(); return; }
          if (event.key === 'Enter' || event.key === ' ') { choose(highlight); return; }
          setHighlight(index => event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : Math.max(0, Math.min(options.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1))));
        } else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
          const now = Date.now();
          const term = (now - search.current.at < 700 ? search.current.text : '') + event.key.toLocaleLowerCase();
          search.current = { text: term, at: now };
          const match = options.findIndex(option => option.label.toLocaleLowerCase().startsWith(term));
          if (!open) show();
          if (match >= 0) setHighlight(match);
        }
      }}>
      <span>{options[selected]?.label || '선택'}</span>
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg>
    </button>
    {open && createPortal(<div className="select-menu-popup" id={id} ref={popup} role="listbox" aria-label={label}>
      {options.map((option, index) => <div key={option.value} id={`${id}-${index}`} role="option"
        aria-selected={option.value === value} data-value={option.value} data-index={index}
        className={highlight === index ? 'select-menu-option highlighted' : 'select-menu-option'}
        onPointerDown={event => event.preventDefault()} onMouseMove={() => setHighlight(index)} onClick={() => choose(index)}>
        <span>{option.label}</span>{option.value === value && <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m3 8 3 3 7-7" /></svg>}
      </div>)}
    </div>, document.body)}
  </>;
}
