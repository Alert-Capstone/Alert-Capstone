// Replay: bounded look-ahead caching, configurable playback and cancellable SVG/image motion.
import { createElement, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { SVGProps } from 'react';
import SelectMenu from '../SelectMenu/SelectMenu';
import './Replay.css';

export function ReplaySpeed({ value, onChange }: { value: number; onChange: (rate: number) => void }) {
  return <div className="replay-speed-control">
    <span>재생 속도</span>
    <SelectMenu label="재생 속도" value={String(value)} onChange={v => onChange(Number(v))}
      options={[{ value: '0.5', label: '0.5×' }, { value: '1', label: '1× (기본)' },
        { value: '2', label: '2×' }, { value: '4', label: '4×' }]} />
  </div>;
}

export const replayMotionMs = (interval: number) => Math.min(360, interval * .75);

export function useReplayCache<T>(scope: string, loader: (index: number, signal: AbortSignal) => Promise<T>) {
  const load = useRef(loader);
  load.current = loader;
  const cache = useMemo(() => {
    type Entry = { promise: Promise<T>; controller: AbortController; settled: boolean };
    const entries = new Map<number, Entry>();
    const trim = () => {
      for (const [index, entry] of entries) {
        if (entries.size <= 12) break;
        if (entry.settled) entries.delete(index);
      }
    };
    return {
      read(index: number) {
        const cached = entries.get(index);
        if (cached) { entries.delete(index); entries.set(index, cached); return cached.promise; }
        const controller = new AbortController();
        const fetcher = load.current;
        const entry: Entry = { controller, settled: false, promise: Promise.resolve().then(() => fetcher(index, controller.signal)) };
        entry.promise = entry.promise.then(value => { entry.settled = true; trim(); return value; }, error => {
          if (entries.get(index) === entry) entries.delete(index);
          throw error;
        });
        entries.set(index, entry); trim();
        return entry.promise;
      },
      clear() { for (const entry of entries.values()) entry.controller.abort(); entries.clear(); },
    };
  }, [scope]);
  useEffect(() => () => cache.clear(), [cache]);
  return cache;
}

const NUMBERS = /-?(?:\d*\.\d+|\d+\.?\d*)(?:e[+-]?\d+)?/gi;
function interpolator(from: string, to: string) {
  const a = (from.match(NUMBERS) || []).map(Number), b = (to.match(NUMBERS) || []).map(Number);
  // Different path commands/null gaps must never be joined by interpolation.
  if (!a.length || a.length !== b.length || from.replace(NUMBERS, '#') !== to.replace(NUMBERS, '#') ||
    [...a, ...b].some(n => !Number.isFinite(n))) return null;
  return (t: number) => { let i = 0; return to.replace(NUMBERS, () => {
    const value = a[i] + (b[i] - a[i]) * t; i += 1; return value.toFixed(3);
  }); };
}

type MotionProps = SVGProps<SVGElement> & { as: 'path' | 'polygon' | 'line' | 'rect' | 'circle' | 'text';
  motionKey: string; duration: number; animate?: boolean };

export function MotionSvg({ as, motionKey, duration, animate = true, ...props }: MotionProps) {
  const ref = useRef<SVGElement>(null);
  const drawn = useRef<{ key: string; attrs: Record<string, string> } | null>(null);
  const attributes: Record<string, string> = {};
  for (const key of ['d', 'points', 'x', 'y', 'x1', 'x2', 'y1', 'y2', 'cx', 'cy', 'width', 'height']) {
    const value = (props as Record<string, unknown>)[key];
    if (typeof value === 'number' || typeof value === 'string') attributes[key] = String(value);
  }
  const signature = JSON.stringify(attributes);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const target: Record<string, string> = JSON.parse(signature);
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    const before = drawn.current;
    const finish = () => {
      for (const [key, value] of Object.entries(target)) node.setAttribute(key, value);
      drawn.current = { key: motionKey, attrs: { ...target } };
      node.removeAttribute('data-animating');
    };
    if (!animate || !before || before.key !== motionKey || reduced.matches || duration <= 0) { finish(); return; }
    const tweens = Object.entries(target).flatMap(([key, value]) => {
      const previous = before.attrs[key];
      const tween = previous !== undefined && previous !== value ? interpolator(previous, value) : null;
      return tween ? [[key, tween] as const] : [];
    });
    if (!tweens.length) { finish(); return; }
    const current = { ...target };
    const paint = (t: number) => {
      for (const [key, tween] of tweens) { current[key] = tween(t); node.setAttribute(key, current[key]); }
      drawn.current = { key: motionKey, attrs: { ...current } };
    };
    paint(0); node.setAttribute('data-animating', 'true');
    const started = performance.now(); let frameId = 0;
    const tick = (now: number) => {
      const progress = Math.min(1, (now - started) / duration);
      if (progress >= 1 || reduced.matches) { finish(); return; }
      paint(1 - (1 - progress) ** 3);
      frameId = requestAnimationFrame(tick);
    };
    frameId = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(frameId); node.removeAttribute('data-animating'); };
  }, [signature, motionKey, duration, animate]);
  return createElement(as, { ...props, ref });
}

export function ReplayFrame({ src, alt, duration, animate }: {
  src: string; alt: string; duration: number; animate: boolean;
}) {
  const last = useRef(src);
  const [previous, setPrevious] = useState<string | null>(null);
  const overlay = useRef<HTMLImageElement>(null);
  useLayoutEffect(() => {
    if (last.current !== src) {
      setPrevious(animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches ? last.current : null);
      last.current = src;
    } else if (!animate) setPrevious(null);
  }, [src, animate]);
  useLayoutEffect(() => {
    if (!previous || !overlay.current) return;
    const animation = overlay.current.animate([{ opacity: 1 }, { opacity: 0 }], { duration, easing: 'ease-out', fill: 'forwards' });
    animation.onfinish = () => setPrevious(null);
    return () => { animation.onfinish = null; animation.cancel(); };
  }, [previous, src, duration]);
  return <div className="replay-frame-stack">
    <img src={src} alt={alt} decoding="sync" />
    {previous && <img ref={overlay} className="replay-frame-previous" src={previous} alt="" aria-hidden="true" />}
  </div>;
}

export function ReplayValue({ text: value, duration, animate }: { text: string; duration: number; animate: boolean }) {
  const ref = useRef<HTMLSpanElement>(null);
  const last = useRef(value);
  useLayoutEffect(() => {
    const changed = last.current !== value; last.current = value;
    if (!changed || !animate || !ref.current || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const animation = ref.current.animate([{ opacity: .7, transform: 'translateY(2px)' }, { opacity: 1, transform: 'translateY(0)' }],
      { duration, easing: 'ease-out' });
    return () => animation.cancel();
  }, [value, duration, animate]);
  return <span ref={ref} className="replay-value">{value}</span>;
}
