import type { ConstellationEdge, ConstellationNode } from '../lib/constellation';

type Star = { node: ConstellationNode; x: number; y: number; vx: number; vy: number; radius: number; pinned: boolean };
type Link = { source: Star; target: Star; edge: ConstellationEdge };
type Point = { x: number; y: number };

export function mountStarCanvas(canvas: HTMLCanvasElement, nodes: ConstellationNode[], edges: ConstellationEdge[],
  choose: (id: string) => void, selected: () => string, linkHint?: (value: string) => void) {
  const ctx = canvas.getContext('2d');
  if (!ctx) return () => {};
  const degree = new Map<string, number>();
  for (const edge of edges) {
    degree.set(edge.source, (degree.get(edge.source) ?? 0) + 1);
    degree.set(edge.target, (degree.get(edge.target) ?? 0) + 1);
  }
  const stars = new Map(nodes.map((node, index) => {
    const compactGroup = nodes.length > 1 && nodes.length <= 4;
    const angle = compactGroup ? index * 2 * Math.PI / nodes.length : index * 2.399963;
    const distance = compactGroup ? 92 : 34 * Math.sqrt(index);
    const radius = node.kind === 'skill' ? Math.min(18, 10 + Math.sqrt(degree.get(node.id) ?? 0)) : 6;
    return [node.id, { node, x: Math.cos(angle) * distance, y: Math.sin(angle) * distance,
      vx: 0, vy: 0, radius, pinned: false } satisfies Star];
  }));
  const points = [...stars.values()];
  const links = edges.flatMap(edge => {
    const source = stars.get(edge.source), target = stars.get(edge.target);
    return source && target ? [{ source, target, edge }] : [];
  });
  const media = matchMedia('(prefers-reduced-motion: reduce)');
  let width = 0, height = 0;
  let zoom = 1, x = 0, y = 0;
  let selection = selected(), hover: Star | undefined;
  let held: { star?: Star; origin: Point; last: Point; moved: boolean } | undefined;
  let frame = 0, tick = 0;
  let oldTheme = '';
  let ink = '', gold = '', cold = '', faint = '', sky = '', conflictInk = '', healthInk = '';
  const resize = new ResizeObserver(([entry]) => {
    const first = width === 0;
    ({ width, height } = entry.contentRect);
    if (first) zoom = Math.min(1.2, Math.max(.17, Math.min(width, height) / (95 + 73 * Math.sqrt(nodes.length))));
    canvas.width = Math.round(width * devicePixelRatio);
    canvas.height = Math.round(height * devicePixelRatio);
  });
  resize.observe(canvas);

  const world = (p: Point) => ({ x: (p.x - width / 2 - x) / zoom, y: (p.y - height / 2 - y) / zoom });
  const screen = (p: Point) => ({ x: width / 2 + x + p.x * zoom, y: height / 2 + y + p.y * zoom });
  const mouse = (event: MouseEvent): Point => {
    const rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  };
  const nearby = (p: Point) => [...points].reverse().find(star => {
    const here = screen(star);
    return Math.hypot(here.x - p.x, here.y - p.y) <= Math.max(12, star.radius * zoom + 4);
  });
  const nearEdge = (p: Point, link: Link) => {
    const a = screen(link.source), b = screen(link.target);
    const dx = b.x - a.x, dy = b.y - a.y;
    const at = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / (dx * dx + dy * dy || 1)));
    return Math.hypot(p.x - (a.x + dx * at), p.y - (a.y + dy * at)) <= 8;
  };

  function relax() {
    const reach = Math.min(points.length, 24);
    for (let index = 0; index < points.length; index++) {
      const a = points[index];
      for (let delta = 1; delta < reach && index + delta < points.length; delta++) {
        const b = points[index + delta];
        const dx = a.x - b.x, dy = a.y - b.y;
        const force = 110 / (dx * dx + dy * dy + 140);
        a.vx += dx * force;
        a.vy += dy * force;
        b.vx -= dx * force;
        b.vy -= dy * force;
      }
    }
    for (const { source, target, edge } of links) {
      const dx = target.x - source.x, dy = target.y - source.y;
      const length = Math.hypot(dx, dy) || 1;
      const force = (length - (edge.kind === 'PITFALL_TRIGGERS_SKILL' ? 134 : 88)) * .028 / length;
      source.vx += dx * force;
      source.vy += dy * force;
      target.vx -= dx * force;
      target.vy -= dy * force;
    }
    for (const star of points) {
      star.vx = (star.vx - star.x * .0011) * .76;
      star.vy = (star.vy - star.y * .0011) * .76;
      if (!star.pinned) { star.x += star.vx; star.y += star.vy; }
    }
  }

  function draw(time: number) {
    frame = requestAnimationFrame(draw);
    if (!width || !height) return;
    const root = document.documentElement.dataset;
    const theme = root.theme + '/' + root.uiStyle + '/' + root.prismPalette;
    if (oldTheme !== theme) {
      oldTheme = theme;
      const style = getComputedStyle(canvas);
      ink = style.getPropertyValue('--star-ink');
      gold = style.getPropertyValue('--star-gold');
      cold = style.getPropertyValue('--star-cold');
      faint = style.getPropertyValue('--star-faint');
      sky = style.getPropertyValue('--star-sky');
      conflictInk = style.getPropertyValue('--star-conflict');
      healthInk = style.getPropertyValue('--star-health');
    }
    selection = selected();
    if (tick++ < 160 && !media.matches) relax();
    ctx!.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    ctx!.fillStyle = sky;
    ctx!.fillRect(0, 0, width, height);
    ctx!.fillStyle = faint;
    ctx!.globalAlpha = .3;
    for (let i = 0; i < 100; i++) {
      ctx!.fillRect((i * 173.219) % width, (i * 91.37) % height, i % 11 === 0 ? 2 : 1, 1);
    }
    const focus = hover?.node.id ?? selection;
    const adjacent = new Set<string>([focus]);
    for (const link of links) {
      const a = screen(link.source), b = screen(link.target);
      const related = !focus || link.edge.source === focus || link.edge.target === focus;
      if (related && focus) { adjacent.add(link.edge.source); adjacent.add(link.edge.target); }
      const bright = link.edge.kind === 'PITFALL_TRIGGERS_SKILL';
      const conflict = link.edge.kind === 'SKILL_TRIGGER_OVERLAP';
      ctx!.globalAlpha = related ? (bright || conflict ? .96 : .53) : .14;
      ctx!.strokeStyle = conflict ? conflictInk : bright ? gold : link.edge.kind === 'SKILL_EVOLVED_TO' ? cold : faint;
      ctx!.lineWidth = bright || conflict ? 1.65 : 1;
      ctx!.setLineDash(conflict || link.edge.kind === 'MEMORY_SUPERSEDES' ? [4, 5] : []);
      ctx!.beginPath();
      ctx!.moveTo(a.x, a.y);
      ctx!.lineTo(b.x, b.y);
      ctx!.stroke();
      if (bright && related) {
        const progress = media.matches ? .6 : (time / 1900 + link.source.x / 97 + 1000) % 1;
        ctx!.fillStyle = gold;
        ctx!.beginPath();
        ctx!.arc(a.x + (b.x - a.x) * progress, a.y + (b.y - a.y) * progress, 3.2, 0, Math.PI * 2);
        ctx!.fill();
      }
      if (link.edge.action && related && focus) {
        ctx!.font = '12px system-ui';
        ctx!.fillStyle = ink;
        ctx!.fillText(link.edge.action, (a.x + b.x) / 2, (a.y + b.y) / 2 - 4);
      }
    }
    const occupied: Array<[number, number, number]> = [];
    const ordered = [...points].sort((a, b) => Number(adjacent.has(b.node.id)) - Number(adjacent.has(a.node.id)));
    for (const star of ordered) {
      const at = screen(star);
      if (at.x < -25 || at.x > width + 25 || at.y < -25 || at.y > height + 25) continue;
      const emphasis = adjacent.has(star.node.id);
      const warm = star.node.kind === 'skill' || star.node.kind === 'memory' && star.node.category === 'pitfall';
      const radius = Math.max(3.5, star.radius * Math.min(1.25, zoom));
      ctx!.globalAlpha = !focus || emphasis ? 1 : .28;
      ctx!.fillStyle = warm ? gold : star.node.kind === 'evidence' ? faint : cold;
      ctx!.beginPath();
      ctx!.arc(at.x, at.y, radius, 0, Math.PI * 2);
      ctx!.fill();
      if (warm || emphasis) {
        ctx!.strokeStyle = ctx!.fillStyle;
        ctx!.globalAlpha *= .44;
        ctx!.setLineDash([]);
        ctx!.beginPath();
        ctx!.arc(at.x, at.y, radius + 5, 0, Math.PI * 2);
        ctx!.stroke();
      }
      const audit = 'audit' in star.node ? star.node.audit : undefined;
      if (audit && (audit.healthStatus === 'BLOATED' || audit.healthStatus === 'RETIRE_CANDIDATE')) {
        ctx!.strokeStyle = healthInk;
        ctx!.globalAlpha = !focus || emphasis ? .94 : .35;
        ctx!.lineWidth = 1.7;
        ctx!.setLineDash(audit.healthStatus === 'RETIRE_CANDIDATE' ? [3, 3] : []);
        ctx!.beginPath();
        ctx!.arc(at.x, at.y, radius + 8, 0, Math.PI * 2);
        ctx!.stroke();
      }
      if (!emphasis && (focus || !['skill', 'skill_discovery'].includes(star.node.kind))) continue;
      ctx!.font = '13px system-ui';
      const label = star.node.label.slice(0, 26);
      const length = ctx!.measureText(label).width;
      const left = Math.max(4, Math.min(width - length - 5, at.x + radius + 8));
      if (occupied.some(([sx, sy, end]) => Math.abs(at.y - sy) < 17 && sx < left + length && end > left)) continue;
      occupied.push([left, at.y, left + length + 5]);
      ctx!.fillStyle = ink;
      ctx!.globalAlpha = 1;
      ctx!.fillText(label, left, at.y + 4);
    }
    ctx!.globalAlpha = 1;
  }
  frame = requestAnimationFrame(draw);

  const down = (event: PointerEvent) => {
    if (event.button !== 0) return;
    const p = mouse(event);
    held = { star: nearby(p), origin: p, last: p, moved: false };
    canvas.setPointerCapture(event.pointerId);
  };
  const move = (event: PointerEvent) => {
    const p = mouse(event);
    if (!held) {
      hover = nearby(p);
      const link = !hover && links.find(item => item.edge.kind === 'SKILL_TRIGGER_OVERLAP' && nearEdge(p, item));
      canvas.dataset.hover = hover || link ? 'true' : 'false';
      linkHint?.(link && link.edge.similarity !== undefined
        ? ['触发重叠 ' + Math.round(link.edge.similarity * 100) + '%', ...(link.edge.keywords ?? [])].join(' / ') : '');
      return;
    }
    held.moved ||= Math.hypot(held.origin.x - p.x, held.origin.y - p.y) > 4;
    if (!held.moved) return;
    if (held.star) {
      Object.assign(held.star, world(p), { pinned: true, vx: 0, vy: 0 });
    } else {
      x += p.x - held.last.x;
      y += p.y - held.last.y;
    }
    held.last = p;
  };
  const up = (event: PointerEvent) => {
    if (held && !held.moved) {
      const link = links.find(item => item.edge.kind === 'PITFALL_TRIGGERS_SKILL' && nearEdge(mouse(event), item));
      choose(held.star?.node.id ?? link?.source.node.id ?? '');
    }
    held = undefined;
  };
  const leave = () => { hover = undefined; linkHint?.(''); };
  const cancel = () => { held = undefined; };
  const wheel = (event: WheelEvent) => {
    event.preventDefault();
    const p = mouse(event), anchor = world(p);
    zoom = Math.max(.15, Math.min(3.5, zoom * Math.exp(-event.deltaY * .0015)));
    x = p.x - width / 2 - anchor.x * zoom;
    y = p.y - height / 2 - anchor.y * zoom;
  };
  canvas.addEventListener('pointerdown', down);
  canvas.addEventListener('pointermove', move);
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointerleave', leave);
  canvas.addEventListener('pointercancel', cancel);
  canvas.addEventListener('wheel', wheel, { passive: false });
  return () => {
    cancelAnimationFrame(frame);
    resize.disconnect();
    linkHint?.('');
    canvas.removeEventListener('pointerdown', down);
    canvas.removeEventListener('pointermove', move);
    canvas.removeEventListener('pointerup', up);
    canvas.removeEventListener('pointerleave', leave);
    canvas.removeEventListener('pointercancel', cancel);
    canvas.removeEventListener('wheel', wheel);
  };
}
