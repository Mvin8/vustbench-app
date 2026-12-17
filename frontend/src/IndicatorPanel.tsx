import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { Button, Collapse, Popover, Table, Tag, Typography } from 'antd';
import { InfoCircleOutlined } from '@ant-design/icons';
import type { Indicator, ServiceProvision } from './api';
import { indicatorValue, syntheticInputsLabel } from './metric';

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

function ServiceDetails({part}: {part: ServiceProvision}) {
  return <div>
    {part.reason || <>{part.within} из {part.demand} за {part.minutes} мин</>}
    {part.weight != null && <> · вес {indicatorValue({value:part.weight,precision:3})}</>}
    {!!part.estimated_count && <div>Вместимость оценили для {part.estimated_count} из {part.count} объектов</div>}
    {!!part.excluded_count && <div>Не учли {part.excluded_count} объектов. {part.exclusion_reason}</div>}
  </div>;
}

function InfoTag({label, content}: {label: string; content?: ReactNode}) {
  const badge = <Tag color="gold">{label}</Tag>;
  if (!content) return badge;
  return <span onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}>
    <Popover trigger={['hover', 'focus', 'click']} placement="top"
      styles={{root:{maxWidth:'min(360px, 90vw)', overflowWrap:'anywhere'}}} content={content}>
      <span tabIndex={0} style={{cursor:'help'}}>{badge}</span>
    </Popover>
  </span>;
}

function Basis({item, sharedLabel}: {item: Indicator; sharedLabel:boolean}) {
  const {basis,period,origin} = item.details ?? {};
  const components = item.details?.components?.filter(part => !part.hidden);
  const synthetic = item.is_synthetic && !sharedLabel;
  const label = item.is_estimated ? 'Оценочное значение' : item.is_test_method ? 'Тестовая методика'
    : origin === 'derived' ? 'Расчёт по статистике' : origin === 'published' ? 'Статистика'
    : components?.length || basis ? 'Как рассчитано' : undefined;
  if (!synthetic && !label) return null;
  const method = origin === 'published' ? undefined : origin === 'derived' || origin === 'approximation'
    ? basis?.replace(/^Табл\..*?\.\s+/u,'').split(/(?<=\.)\s+(?=[А-ЯЁ])/u)[0]
    : basis;
  const content = <div>
    {item.is_estimated && item.is_test_method && <div>Тестовая методика</div>}
    {period && <Typography.Text type="secondary">{period}</Typography.Text>}
    {!!components?.length ? components.map(part=><div key={part.service}>
      <strong>{part.name}</strong> · {indicatorValue({value:part.value,precision:item.precision})}
      <ServiceDetails part={part} />
    </div>) : method && !/Росстат|Петростат|Фонд развития|Табл\./iu.test(method) &&
      <div>{method.replace(/^Пешком до [a-z_]+, норматив /, 'Пешком за ')}</div>}
    {!period && !method && !components?.length && (item.is_test_method
      ? 'Методика проходит проверку.' : 'Часть данных рассчитана приближённо.')}
  </div>;
  return <div>
    {synthetic && <Tag color="gold">{syntheticInputsLabel}</Tag>}
    {label && <InfoTag label={label} content={content} />}
  </div>;
}

export default function IndicatorPanel({items,selectedId,onSelect,mobile}: Props) {
  const {root,keys}=useMemo(() => groupedIndicators(items),[items]);
  const [collapsed,setCollapsed]=useState<string[]>([]);
  const active=keys.filter(key=>!collapsed.includes(key));
  const sharedLabel=items.length>0 && items.every(item=>item.is_synthetic);
  const table=(indicators: Indicator[]) => <Table<Indicator> size="small" rowKey="id" pagination={false}
    dataSource={indicators} scroll={mobile ? {x:650} : undefined}
    columns={[
      {title:'№ показателя',dataIndex:'number',width:122},
      {title:'Название',dataIndex:'name',render:(name: string,item)=>{
        const reason = item.value === null && !item.details?.components?.length && item.reason;
        return <>{name}
          <Basis item={item} sharedLabel={sharedLabel}/>
          {reason && <span onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}>
            {' '}<Popover trigger={['hover', 'focus', 'click']} placement="top"
              styles={{root:{maxWidth:'min(320px, 90vw)', overflowWrap:'anywhere'}}}
              content={reason}>
              <Button size="small" type="text" icon={<InfoCircleOutlined />} aria-label={`Почему нет значения: ${name}`} />
            </Popover>
          </span>}</>;
      }},
      {title:'Единица измерения',dataIndex:'unit',width:160},
      {title:'Значение',width:indicators.some(item=>indicatorValue(item).length>10) ? 160 : 96,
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
    {sharedLabel && <Tag color="gold">{syntheticInputsLabel}</Tag>}
    {root.indicators.length>0 && table(root.indicators)}
    {sections(root.groups)}
  </div>;
}
