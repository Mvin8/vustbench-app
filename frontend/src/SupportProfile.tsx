import { useId } from 'react';
import { Card, Flex, Typography, theme } from 'antd';
import type { Indicator } from './api';
import { indicatorValue } from './metric';

interface Props { dimensions: Pick<Indicator, 'value' | 'precision'>[]; name: string; stateLabel?: string; before?: (number|null)[] }

export default function SupportProfile({dimensions, name, stateLabel, before}: Props) {
  const {token} = theme.useToken();
  const marker = useId();
  // Formula (35*): work (left), leisure (right), development (top), risk (bottom).
  const axes = [
    {metric: dimensions[2], x: 0, y: -1, label: 'Развитие', lx: 220, ly: 20, anchor: 'middle'},
    {metric: dimensions[1], x: 1, y: 0, label: 'Траты', lx: 354, ly: 165, anchor: 'start'},
    {metric: dimensions[3], x: 0, y: 1, label: 'Риски', lx: 220, ly: 308, anchor: 'middle'},
    {metric: dimensions[0], x: -1, y: 0, label: 'Доход', lx: 90, ly: 165, anchor: 'end'},
  ];
  const points = axes.map(axis => axis.metric?.value === null || !axis.metric
    ? null : [220 + axis.x * axis.metric.value * 104, 160 + axis.y * axis.metric.value * 104]);
  const previous = axes.map((axis,i)=>{
    const value=before?.[[2,1,3,0][i]!];
    return value==null ? null : [220+axis.x*value*104,160+axis.y*value*104];
  });
  const series = [
    ...(before ? [{label:'Было', points:previous, color:'#777', dashed:true}] : []),
    {label:'Стало', points, color:token.colorError, dashed:false},
  ];
  const description = axes.map(axis => `${axis.label}: ${axis.metric ? indicatorValue(axis.metric) : '—'}`).join(', ');
  return <Card size="small" className="support-profile" styles={{title:{whiteSpace:'normal'}}}
    title={<Flex align="center" justify="space-between" wrap gap={4}>
      <span>Профиль поддержки типов времяпровождения</span>
      {stateLabel && <Typography.Text type="secondary">{stateLabel}</Typography.Text>}
    </Flex>}>
    {before && <Flex justify="center" gap="middle">
      {series.map(({label,color,dashed})=><Flex key={label} align="center" gap={4}>
        <span style={{width:20,borderTop:`2px ${dashed?'dashed':'solid'} ${color}`}}/>{label}
      </Flex>)}
    </Flex>}
    <svg viewBox="30 0 380 320" role="img" aria-label={`Профиль ${name}. ${description}`}>
      <defs><marker id={marker} markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6" fill={token.colorTextSecondary} /></marker></defs>
      <polygon points="220,56 324,160 220,264 116,160"
        fill="none" stroke={token.colorBorderSecondary} strokeDasharray="4 4" />
      {axes.map(axis => <g key={axis.label}>
        <line x1="220" y1="160" x2={220+axis.x*122} y2={160+axis.y*122} stroke={token.colorTextSecondary} markerEnd={`url(#${marker})`} />
        <text x={axis.lx} y={axis.ly} textAnchor={axis.anchor as 'start' | 'middle' | 'end'} fill={token.colorText} fontSize="14">
          {axis.label}
        </text>
      </g>)}
      <text x="230" y="57" fill={token.colorTextSecondary} fontSize="10">1</text>
      {/* Keep the dashed baseline visible when the two profiles overlap. */}
      {series.slice().reverse().map(({label,points:vertices,color,dashed})=><g key={label}>
        {!dashed && vertices.every(p=>p!=null) &&
          <polygon points={vertices.map(p=>p!.join(',')).join(' ')} fill={color} fillOpacity={0.075}/>}
        {vertices.map((p,i)=>{
          const next=vertices[(i+1)%4];
          return p && next && <line key={i} x1={p[0]} y1={p[1]} x2={next[0]} y2={next[1]}
            stroke={color} strokeWidth={dashed?2.5:2} strokeDasharray={dashed?'6 5':undefined}/>;
        })}
        {vertices.map((p,i)=>p && <circle key={i} cx={p[0]} cy={p[1]} r={dashed?5:3.5}
          stroke={color} fill={dashed?'none':color}/>)}
      </g>)}
      {axes.map(axis => <g key={axis.label}>
        <text x={220 + axis.x*101 + (axis.x === 0 ? 23 : 0)} y={160 + axis.y*85 + (axis.y === 0 ? -16 : 0)}
          paintOrder="stroke" stroke={token.colorBgContainer} strokeWidth={3} textAnchor={axis.x === -1 ? 'end' : 'start'} fill={token.colorTextSecondary} fontSize="14">
          {axis.metric ? indicatorValue(axis.metric) : '—'}
        </text>
      </g>)}
    </svg>
  </Card>;
}
