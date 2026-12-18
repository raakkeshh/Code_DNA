import { useEffect, useRef } from 'react';
import cytoscape, { type Core, type NodeSingular } from 'cytoscape';
import { Download, Maximize2, ZoomIn, ZoomOut } from 'lucide-react';
import type { GraphEdgeDTO, GraphNodeDTO } from '../types/api';

interface CytoscapeCanvasProps {
  nodes: GraphNodeDTO[];
  edges: GraphEdgeDTO[];
  selectedNodeId: string | null;
  highlightCycles?: boolean;
  layoutName?: 'cose' | 'breadthfirst' | 'concentric';
  onSelectNode?: (node: GraphNodeDTO | null) => void;
  heightClass?: string;
}

const MODULE_PALETTE = ['#FFFFFF', '#F7F5EF', '#F2EFE6', '#F4F6F7', '#F9F6EE'];

function moduleGroupColor(filePath?: string | null): string {
  if (!filePath) return '#FFFFFF';
  const topDir = filePath.split('/')[0] || filePath;
  let hash = 0;
  for (let i = 0; i < topDir.length; i += 1) {
    hash = (hash * 31 + topDir.charCodeAt(i)) >>> 0;
  }
  return MODULE_PALETTE[hash % MODULE_PALETTE.length];
}

export function CytoscapeCanvas({
  nodes,
  edges,
  selectedNodeId,
  highlightCycles = true,
  layoutName = 'cose',
  onSelectNode,
  heightClass = 'h-[560px]',
}: CytoscapeCanvasProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<Core | null>(null);

  useEffect(() => {
    if (!containerRef.current) return;

    const cyElements = [
      ...nodes.map((n) => ({
        data: {
          id: n.id,
          label: n.name || n.qualified_name || n.id,
          nodeType: n.type,
          groupBgColor: moduleGroupColor(n.file_path),
          inCycle: Boolean(n.in_cycle && highlightCycles),
          isExternal: n.is_internal === false,
          impactRole: n.impact_role || '',
          rawNode: n,
        },
      })),
      ...edges.map((e) => ({
        data: {
          id: e.id,
          source: e.source,
          target: e.target,
          relationship: e.relationship,
          inCycle: Boolean(e.in_cycle && highlightCycles),
        },
      })),
    ];

    const cy = cytoscape({
      container: containerRef.current,
      elements: cyElements,
      minZoom: 0.25,
      maxZoom: 2.8,
      style: [
        {
          selector: 'node',
          style: {
            label: 'data(label)',
            'font-family': 'Inter, system-ui, sans-serif',
            'font-size': '11px',
            color: '#263C48',
            'text-valign': 'center',
            'text-halign': 'center',
            'text-wrap': 'ellipsis',
            'text-max-width': '160px',
            'background-color': 'data(groupBgColor)',
            'border-width': 1.4,
            'border-color': '#263C48',
            shape: 'round-rectangle',
            width: (ele: NodeSingular) =>
              Math.min(200, Math.max(72, String(ele.data('label') || '').length * 6.8 + 22)),
            height: 30,
            padding: '8px',
          },
        },
        {
          selector: 'node[nodeType = "function"], node[nodeType = "method"], node[nodeType = "nested_function"]',
          style: {
            'background-color': '#EFECE3',
            'border-color': '#5F717A',
            shape: 'ellipse',
            height: 30,
          },
        },
        {
          selector: 'node[?isExternal]',
          style: {
            'background-color': '#FAF9F5',
            'border-style': 'dashed',
            'border-color': '#9CA8AE',
            color: '#5F717A',
          },
        },
        {
          selector: 'node[?inCycle]',
          style: {
            'background-color': '#FBF0EF',
            'border-color': '#A83832',
            'border-width': 2,
          },
        },
        {
          selector: 'node[impactRole = "target"]',
          style: {
            'background-color': '#263C48',
            'border-color': '#263C48',
            color: '#FFFFFF',
            'border-width': 2,
          },
        },
        {
          selector: 'node[impactRole = "direct"]',
          style: {
            'background-color': '#FAF3E6',
            'border-color': '#B86A4B',
            'border-width': 2,
          },
        },
        {
          selector: 'node[impactRole = "indirect"]',
          style: {
            'background-color': '#EEF6F2',
            'border-color': '#2E6F52',
            'border-width': 1.6,
          },
        },
        {
          selector: 'edge',
          style: {
            width: 1.5,
            'line-color': '#5F717A',
            'target-arrow-color': '#5F717A',
            'target-arrow-shape': 'triangle',
            'curve-style': 'bezier',
            'arrow-scale': 0.85,
          },
        },
        {
          selector: 'edge[relationship = "IMPORTS"]',
          style: {
            'line-style': 'dashed',
            'line-color': '#8A969C',
            'target-arrow-color': '#8A969C',
          },
        },
        {
          selector: 'edge[relationship = "INHERITS"]',
          style: {
            'line-style': 'dotted',
            'line-color': '#B86A4B',
            'target-arrow-color': '#B86A4B',
            'target-arrow-shape': 'triangle-tee',
          },
        },
        {
          selector: 'edge[?inCycle]',
          style: {
            'line-color': '#A83832',
            'target-arrow-color': '#A83832',
            width: 2,
          },
        },
        {
          selector: '.faded',
          style: {
            opacity: 0.22,
          },
        },
        {
          selector: '.selected-focus',
          style: {
            'border-width': 2.5,
            'border-color': '#B86A4B',
          },
        },
      ],
      layout:
        layoutName === 'cose'
          ? {
              name: 'cose',
              animate: false,
              fit: true,
              padding: 32,
              nodeRepulsion: () => 9500,
              idealEdgeLength: () => 120,
              nodeOverlap: 26,
              componentSpacing: 75,
            }
          : layoutName === 'breadthfirst'
            ? {
                name: 'breadthfirst',
                animate: false,
                fit: true,
                padding: 32,
                directed: true,
                spacingFactor: 1.4,
              }
            : {
                name: 'concentric',
                animate: false,
                fit: true,
                padding: 32,
                minNodeSpacing: 46,
              },
    });

    cy.one('layoutstop', () => {
      cy.fit(undefined, 28);
    });

    cy.on('tap', 'node', (evt) => {
      const data = evt.target.data('rawNode') as GraphNodeDTO;
      onSelectNode?.(data);
    });

    cy.on('tap', (evt) => {
      if (evt.target === cy) {
        onSelectNode?.(null);
      }
    });

    cyRef.current = cy;
    return () => {
      cy.destroy();
      cyRef.current = null;
    };
  }, [nodes, edges, highlightCycles, layoutName, onSelectNode]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.elements().removeClass('faded selected-focus');
    if (!selectedNodeId) return;
    const node = cy.getElementById(selectedNodeId);
    if (!node || node.empty()) return;
    const hood = node.closedNeighborhood();
    cy.elements().not(hood).addClass('faded');
    node.addClass('selected-focus');
  }, [selectedNodeId]);

  const handleExportPng = () => {
    const cy = cyRef.current;
    if (!cy) return;
    const dataUrl = cy.png({ bg: '#FFFFFF', full: true, scale: 2 });
    const link = document.createElement('a');
    link.href = dataUrl;
    link.download = 'codedna-dependencies.png';
    link.click();
  };

  return (
    <div className="relative overflow-hidden rounded-lg border border-border bg-surface">
      <div className="absolute right-3 top-3 z-10 flex items-center gap-1 rounded-md border border-border bg-surface/95 p-1">
        <button
          type="button"
          onClick={() => cyRef.current?.zoom((cyRef.current?.zoom() || 1) * 1.2)}
          aria-label="Zoom in graph"
          className="rounded p-1.5 text-ink hover:bg-subtle"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => cyRef.current?.zoom((cyRef.current?.zoom() || 1) * 0.8)}
          aria-label="Zoom out graph"
          className="rounded p-1.5 text-ink hover:bg-subtle"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => cyRef.current?.fit(undefined, 28)}
          aria-label="Reset graph view"
          title="Reset view"
          className="rounded p-1.5 text-ink hover:bg-subtle"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={handleExportPng}
          aria-label="Export graph as PNG"
          title="Export PNG"
          className="rounded p-1.5 text-ink hover:bg-subtle"
        >
          <Download className="h-3.5 w-3.5" />
        </button>
      </div>

      <div ref={containerRef} className={`w-full ${heightClass}`} />

      <div className="flex flex-wrap items-center gap-5 border-t border-border bg-canvas px-4 py-2.5 text-[11px] text-muted">
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-3.5 rounded-sm border border-ink bg-surface" />
          File
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 rounded-full border border-muted bg-subtle" />
          Function / Class
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 rounded-sm border border-danger bg-[#FBF0EF]" />
          Circular dependency
        </span>
      </div>
    </div>
  );
}
