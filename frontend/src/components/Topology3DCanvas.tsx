import React, { useEffect, useRef, useState } from 'react';

export interface Node3DInput {
  hostname: string;
  vendor: string;
  sourceIp: string;
  status: 'healthy' | 'warning' | 'critical';
  eventCount: number;
}

interface Props {
  nodes: Node3DInput[];
  selectedHost: string | null;
  onSelectHost: (hostname: string) => void;
}

interface Vec3 {
  x: number;
  y: number;
  z: number;
}

interface ProjectedNode {
  node: Node3DInput;
  sx: number;
  sy: number;
  scale: number;
  z: number;
  r: number;
}

function rotatePoint(p: Vec3, rx: number, ry: number): Vec3 {
  const cosY = Math.cos(ry);
  const sinY = Math.sin(ry);
  const x1 = p.x * cosY - p.z * sinY;
  const z1 = p.x * sinY + p.z * cosY;

  const cosX = Math.cos(rx);
  const sinX = Math.sin(rx);
  const y2 = p.y * cosX - z1 * sinX;
  const z2 = p.y * sinX + z1 * cosX;

  return { x: x1, y: y2, z: z2 };
}

export const Topology3DCanvas: React.FC<Props> = ({ nodes, selectedHost, onSelectHost }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const rotRef = useRef({ rx: 0.34, ry: 0.4 });
  const dragRef = useRef<{ active: boolean; lastX: number; lastY: number; moved: boolean }>({
    active: false,
    lastX: 0,
    lastY: 0,
    moved: false,
  });
  const zoomRef = useRef(1);
  const projectedRef = useRef<ProjectedNode[]>([]);
  const [autoSpin, setAutoSpin] = useState(true);
  const [hoveredNode, setHoveredNode] = useState<{ node: Node3DInput; x: number; y: number } | null>(null);
  const autoSpinRef = useRef(true);
  autoSpinRef.current = autoSpin;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let animId = 0;
    let tick = 0;

    // Generate deterministic 3D starfield background
    const stars: Vec3[] = Array.from({ length: 65 }, (_, i) => {
      const a = i * 2.39996;
      const r = 260 + (i % 5) * 38;
      return {
        x: Math.cos(a) * r,
        y: ((i % 9) - 4) * 55,
        z: Math.sin(a) * r,
      };
    });

    const render = () => {
      tick += 0.016;
      if (autoSpinRef.current && !dragRef.current.active) {
        rotRef.current.ry += 0.0038;
      }

      const dpr = window.devicePixelRatio || 1;
      const rect = canvas.getBoundingClientRect();
      if (canvas.width !== Math.floor(rect.width * dpr) || canvas.height !== Math.floor(rect.height * dpr)) {
        canvas.width = Math.floor(rect.width * dpr);
        canvas.height = Math.floor(rect.height * dpr);
      }

      const w = rect.width;
      const h = rect.height;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // Deep cyber space background
      const bg = ctx.createRadialGradient(w / 2, h / 2, 20, w / 2, h / 2, Math.max(w, h) * 0.7);
      bg.addColorStop(0, '#0c182c');
      bg.addColorStop(0.6, '#080d18');
      bg.addColorStop(1, '#04060b');
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, w, h);

      const r3d = Math.max(185, Math.min(340, 145 + nodes.length * 7));
      const fov = 540 * zoomRef.current;
      const camZ = r3d * 2.55;
      const { rx, ry } = rotRef.current;

      const project = (p: Vec3) => {
        const rp = rotatePoint(p, rx, ry);
        const denom = Math.max(80, camZ + rp.z);
        const scale = fov / denom;
        return {
          sx: w / 2 + rp.x * scale,
          sy: h / 2 + rp.y * scale,
          scale,
          z: rp.z,
        };
      };

      // Draw 3D background stars
      for (const s of stars) {
        const ps = project(s);
        ctx.fillStyle = `rgba(56, 189, 248, ${Math.max(0.08, 0.35 - ps.z / 1200)})`;
        ctx.beginPath();
        ctx.arc(ps.sx, ps.sy, Math.max(0.8, 1.4 * ps.scale), 0, Math.PI * 2);
        ctx.fill();
      }

      // Draw 3D orbital rings
      const drawRing = (radius: number, tilt: number, color: string) => {
        ctx.beginPath();
        for (let i = 0; i <= 64; i++) {
          const a = (i / 64) * Math.PI * 2;
          const pt = project({
            x: Math.cos(a) * radius,
            y: Math.sin(a) * radius * Math.sin(tilt),
            z: Math.sin(a) * radius * Math.cos(tilt),
          });
          if (i === 0) ctx.moveTo(pt.sx, pt.sy);
          else ctx.lineTo(pt.sx, pt.sy);
        }
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.stroke();
      };

      drawRing(r3d, 0.15, 'rgba(34, 211, 238, 0.16)');
      drawRing(r3d * 1.22, -0.35, 'rgba(99, 102, 241, 0.14)');

      // Distribute nodes on a 3D Fibonacci-like orbital shell
      const nodePositions3D: Array<{ node: Node3DInput; p: Vec3 }> = nodes.map((node, idx) => {
        const count = Math.max(1, nodes.length);
        const phi = Math.acos(1 - (2 * (idx + 0.5)) / count);
        const theta = Math.PI * (1 + Math.sqrt(5)) * idx;
        return {
          node,
          p: {
            x: r3d * Math.sin(phi) * Math.cos(theta),
            y: r3d * Math.cos(phi) * 0.72,
            z: r3d * Math.sin(phi) * Math.sin(theta),
          },
        };
      });

      const centerProj = project({ x: 0, y: 0, z: 0 });
      const projectedNodes: ProjectedNode[] = nodePositions3D.map(({ node, p }) => {
        const pr = project(p);
        return {
          node,
          sx: pr.sx,
          sy: pr.sy,
          scale: pr.scale,
          z: pr.z,
          r: Math.max(10, 17 * pr.scale),
        };
      });

      projectedRef.current = projectedNodes;

      // Sort back-to-front (painter's algorithm)
      const itemsToDraw: Array<{ z: number; draw: () => void }> = [];

      // Center Core BE1
      itemsToDraw.push({
        z: centerProj.z,
        draw: () => {
          const r = 28 * centerProj.scale;
          const halo = ctx.createRadialGradient(centerProj.sx, centerProj.sy, r * 0.2, centerProj.sx, centerProj.sy, r * 2.2);
          halo.addColorStop(0, 'rgba(34, 211, 238, 0.45)');
          halo.addColorStop(1, 'rgba(34, 211, 238, 0)');
          ctx.fillStyle = halo;
          ctx.beginPath();
          ctx.arc(centerProj.sx, centerProj.sy, r * 2.2, 0, Math.PI * 2);
          ctx.fill();

          const sphere = ctx.createRadialGradient(
            centerProj.sx - r * 0.3,
            centerProj.sy - r * 0.3,
            r * 0.1,
            centerProj.sx,
            centerProj.sy,
            r
          );
          sphere.addColorStop(0, '#67e8f9');
          sphere.addColorStop(0.55, '#0891b2');
          sphere.addColorStop(1, '#083344');
          ctx.fillStyle = sphere;
          ctx.beginPath();
          ctx.arc(centerProj.sx, centerProj.sy, r, 0, Math.PI * 2);
          ctx.fill();

          ctx.strokeStyle = '#a5f3fc';
          ctx.lineWidth = 1.5;
          ctx.stroke();

          ctx.fillStyle = '#ffffff';
          ctx.font = `bold ${Math.max(9, Math.round(10 * centerProj.scale))}px monospace`;
          ctx.textAlign = 'center';
          ctx.fillText('N4.2 BE1', centerProj.sx, centerProj.sy + 3.5);
        },
      });

      // Links + Telemetry Pulses + Router Spheres
      projectedNodes.forEach((pn, idx) => {
        const isSel = pn.node.hostname === selectedHost;
        const col =
          pn.node.status === 'critical'
            ? '#f43f5e'
            : pn.node.status === 'warning'
            ? '#fbbf24'
            : '#10b981';

        // 3D Link Line
        itemsToDraw.push({
          z: (pn.z + centerProj.z) / 2 + 1,
          draw: () => {
            ctx.beginPath();
            ctx.moveTo(pn.sx, pn.sy);
            ctx.lineTo(centerProj.sx, centerProj.sy);
            ctx.strokeStyle = col;
            ctx.globalAlpha = isSel ? 0.9 : Math.max(0.2, 0.55 - pn.z / 500);
            ctx.lineWidth = isSel ? 2.5 : 1.3;
            ctx.stroke();
            ctx.globalAlpha = 1;

            // Animated 3D Data Packet traveling along link
            const t = (tick * 0.6 + idx * 0.17) % 1;
            const px = pn.sx + (centerProj.sx - pn.sx) * t;
            const py = pn.sy + (centerProj.sy - pn.sy) * t;
            ctx.fillStyle = '#ffffff';
            ctx.shadowColor = col;
            ctx.shadowBlur = 8;
            ctx.beginPath();
            ctx.arc(px, py, 2.5 * pn.scale, 0, Math.PI * 2);
            ctx.fill();
            ctx.shadowBlur = 0;
          },
        });

        // 3D Router Sphere
        itemsToDraw.push({
          z: pn.z,
          draw: () => {
            const r = pn.r;
            const alpha = Math.max(0.45, Math.min(1, 1 - pn.z / 450));
            ctx.globalAlpha = alpha;

            if (pn.node.status === 'critical' || isSel) {
              const pulse = 1 + 0.25 * Math.sin(tick * 4 + idx);
              ctx.beginPath();
              ctx.arc(pn.sx, pn.sy, r * 1.45 * pulse, 0, Math.PI * 2);
              ctx.strokeStyle = isSel ? '#22d3ee' : col;
              ctx.lineWidth = 1.5;
              ctx.stroke();
            }

            const sphere = ctx.createRadialGradient(pn.sx - r * 0.3, pn.sy - r * 0.3, r * 0.1, pn.sx, pn.sy, r);
            sphere.addColorStop(0, '#ffffff');
            sphere.addColorStop(0.35, col);
            sphere.addColorStop(1, '#090d16');
            ctx.fillStyle = sphere;
            ctx.beginPath();
            ctx.arc(pn.sx, pn.sy, r, 0, Math.PI * 2);
            ctx.fill();

            // Smart LOD label culling: only show text for front hemisphere, selected, or small topologies
            const showLabel = isSel || nodes.length <= 14 || pn.z < 20;
            if (showLabel) {
              ctx.fillStyle = isSel ? '#67e8f9' : '#e2e8f0';
              ctx.font = `${isSel ? 'bold ' : ''}${Math.max(9, Math.round(10.5 * pn.scale))}px monospace`;
              ctx.textAlign = 'center';
              ctx.fillText(pn.node.hostname, pn.sx, pn.sy + r + 13);
            }

            ctx.globalAlpha = 1;
          },
        });
      });

      itemsToDraw.sort((a, b) => b.z - a.z);
      for (const item of itemsToDraw) item.draw();

      animId = window.requestAnimationFrame(render);
    };

    animId = window.requestAnimationFrame(render);
    return () => window.cancelAnimationFrame(animId);
  }, [nodes, selectedHost]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    dragRef.current = { active: true, lastX: e.clientX, lastY: e.clientY, moved: false };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;

    if (dragRef.current.active) {
      const dx = e.clientX - dragRef.current.lastX;
      const dy = e.clientY - dragRef.current.lastY;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) dragRef.current.moved = true;
      rotRef.current.ry += dx * 0.007;
      rotRef.current.rx = Math.max(-1.2, Math.min(1.2, rotRef.current.rx + dy * 0.007));
      dragRef.current.lastX = e.clientX;
      dragRef.current.lastY = e.clientY;
      setHoveredNode(null);
      return;
    }

    let hit: ProjectedNode | null = null;
    for (const pn of projectedRef.current) {
      if (Math.hypot(mx - pn.sx, my - pn.sy) <= pn.r + 6 && (!hit || pn.z < hit.z)) {
        hit = pn;
      }
    }
    setHoveredNode(hit ? { node: hit.node, x: mx, y: my } : null);
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const wasMoved = dragRef.current.moved;
    dragRef.current.active = false;
    if (wasMoved) return;

    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;

    // Hit-test closest 3D node
    let hit: ProjectedNode | null = null;
    for (const pn of projectedRef.current) {
      const dist = Math.hypot(x - pn.sx, y - pn.sy);
      if (dist <= pn.r + 8 && (!hit || pn.z < hit.z)) {
        hit = pn;
      }
    }
    if (hit) onSelectHost(hit.node.hostname);
  };

  return (
    <div className="relative rounded-xl overflow-hidden border border-cyan-500/25">
      <canvas
        ref={canvasRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={() => {
          dragRef.current.active = false;
        }}
        onWheel={(e) => {
          e.preventDefault();
          zoomRef.current = Math.max(0.6, Math.min(1.8, zoomRef.current - e.deltaY * 0.001));
        }}
        className="w-full h-[520px] cursor-grab active:cursor-grabbing block"
      />
      <div className="absolute bottom-3 left-3 flex items-center gap-2">
        <button
          onClick={() => setAutoSpin((s) => !s)}
          className="px-3 py-1 rounded-lg bg-black/60 hover:bg-black/80 border border-cyan-500/35 text-[11px] font-mono text-cyan-300 backdrop-blur"
        >
          {autoSpin ? '⏸ Dừng xoay 3D' : '▶ Tự xoay 3D'}
        </button>
        <span className="px-2.5 py-1 rounded-lg bg-black/50 border border-white/10 text-[10px] font-mono text-slate-400">
          Kéo chuột xoay 360° · Cuộn để Zoom · Bấm Node để xem
        </span>
      </div>
      {hoveredNode && (
        <div
          style={{ left: Math.min(hoveredNode.x + 14, 420), top: Math.max(12, hoveredNode.y - 24) }}
          className="pointer-events-none absolute px-3 py-2 rounded-xl bg-[#090d16]/95 border border-cyan-400/50 shadow-2xl text-xs font-mono backdrop-blur-md space-y-0.5"
        >
          <div className="text-white font-bold">{hoveredNode.node.hostname}</div>
          <div className="text-cyan-300 text-[11px]">
            {hoveredNode.node.vendor.toUpperCase()} · {hoveredNode.node.sourceIp}
          </div>
          <div className="text-[10px] text-slate-300">
            Status: <span className="uppercase font-semibold">{hoveredNode.node.status}</span> ·{' '}
            {hoveredNode.node.eventCount} events
          </div>
        </div>
      )}
    </div>
  );
};
