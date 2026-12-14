import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Button, Collapse, Popover, Table, Tag, Typography } from 'antd';
import type { Indicator } from './api';
import { indicatorValue, provenanceLabel } from './metric';

interface Group {
  id: string;
  number: string;
  name: string;
  groups: Group[];
  indicators: Indicator[];
}
interface Props { items: Indicator[]; selectedId?: string; onSelect: (item: Indicator) => void; mobile: boolean }

function groupedIndicators(items: Indicator[]) {
  const root: Group={id:'root',name:'',number:'',groups:[],indicators:[]};
  const groups=new Map<string,Group>();
  for (const indicator of items) {
    let parent=root;
    for (const group of indicator.groups ?? []) {
      const id=group.number || group.name;
      let child=groups.get(id);
      if (!child) {
        child={id,...group,groups:[],indicators:[]};
        groups.set(id,child);
        parent.groups.push(child);
      }
      parent=child;
    }
    parent.indicators.push(indicator);
  }
  return {root,keys:[...groups.keys()]};
}

export default function IndicatorPanel({items,selectedId,onSelect,mobile}: Props) {
  const {root,keys}=useMemo(() => groupedIndicators(items),[items]);
  const [collapsed,setCollapsed]=useState<string[]>([]);
  const active=keys.filter(key=>!collapsed.includes(key));
  const table=(indicators: Indicator[]) => <Table<Indicator> size="small" rowKey="id" pagination={false}
    dataSource={indicators} scroll={mobile ? {x:500} : undefined}
    columns={[
      {title:'№ показателя',dataIndex:'number',width:76},
      {title:'Название',dataIndex:'name',render:(name: string,item)=>{
        const label = provenanceLabel(item);
        const reason = item.value === null && item.reason;
        return <>{name}{label && <><br /><Tag color="gold">{label}</Tag></>}
          {item.is_estimated && <Tag color="gold">Оценочное значение</Tag>}
          {reason && <span onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}>
            {' '}<Popover trigger={['hover', 'click']} placement="top"
              styles={{root:{maxWidth:'min(320px, 90vw)', overflowWrap:'anywhere'}}}
              content={<Typography.Text type="danger">{reason}</Typography.Text>}>
              <Button size="small" color="danger" variant="filled" aria-label={`Почему нет значения: ${name}`}>
                <strong>!</strong>
              </Button>
            </Popover>
          </span>}</>;
      }},
      {title:'Единица измерения',dataIndex:'unit',width:82},
      {title:'Значение',width:indicators.some(item=>indicatorValue(item).length>10) ? 160 : 80,
        align:'right',render:(_,item)=>indicatorValue(item)},
    ]}
    rowClassName={item=>item.id===selectedId ? 'ant-table-row-selected' : ''}
    onRow={item=>({
      onClick:()=>onSelect(item),
      onKeyDown:event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onSelect(item);}},
      tabIndex:item.map?.available ? 0 : -1,
      'aria-selected':item.id===selectedId,
      style:{cursor:item.map?.available ? 'pointer' : 'default'},
    })} />;
  const sections=(groups: Group[]): ReactNode => <Collapse size="small" bordered={false}
    activeKey={active} onChange={selected=>{
      const expanded=new Set(Array.isArray(selected) ? selected : [selected]);
      const siblings=groups.map(group=>group.id);
      setCollapsed(previous=>[
        ...previous.filter(id=>!siblings.includes(id)), ...siblings.filter(id=>!expanded.has(id)),
      ]);
    }} items={groups.map(group=>({key:group.id,label:group.number ? `${group.number}. ${group.name}` : group.name,
      children:<>{group.indicators.length>0 && table(group.indicators)}{group.groups.length>0 && sections(group.groups)}</>,
    }))} />;
  return <div className="indicator-sections">
    {root.indicators.length>0 && table(root.indicators)}
    {sections(root.groups)}
  </div>;
}
