import { useMemo, useState } from 'react';
import { indicatorSections } from './indicatorCatalog';
import { Button, Collapse, Empty, Flex, Input, Popover, Select, Space, Table, Tag, Typography, theme } from 'antd';
import { DownOutlined, InfoCircleOutlined, RightOutlined, SearchOutlined } from '@ant-design/icons';
import type { Indicator, ScenarioState, ServiceProvision, SettlementGroup } from './api';
import { indicatorBasisLabel, indicatorValue } from './metric';
import SupportProfile from './SupportProfile';

interface Props {
  typology?: SettlementGroup[];
  state?: ScenarioState;
  grouping?: Record<string, string[]>;
  items: Indicator[];
  selectedId?: string;
  onSelect: (item: Indicator) => void;
  mobile: boolean;
}

function Typology({group, state}: {group:SettlementGroup; state?:ScenarioState}) {
  return <Space orientation="vertical" className="full-width">
    <div className="profile-pair">
      {[group.baseline, group.scenario].map((profile,index)=>profile && <div key={index}>
        <SupportProfile name={group.name} stateLabel={group.scenario ? (index ? 'Проект' : 'Исходное') : undefined}
          dimensions={profile.axes.map(value=>({value,precision:3}))} />
        {profile.type_name ? <Typography.Text><strong>Тип {profile.type_id}.</strong> {profile.type_name}</Typography.Text>
          : <Typography.Text type="secondary">{profile.reason ?? 'Тип не определён'}</Typography.Text>}
      </div>)}
    </div>
    {state==='delta' && group.delta && <Space wrap>
      {['Деятельность','Досуг','Развитие','Поддержка при рисках'].map((name,index)=>{
        const value=group.delta?.[index] ?? null;
        return <span key={name}>{name} {value!=null && value>0 ? '+' : ''}{indicatorValue({value,precision:3})}</span>;
      })}
    </Space>}
    {group.reason && <Typography.Text type="secondary">{group.reason}</Typography.Text>}
  </Space>;
}

function ServiceDetails({part}: {part: ServiceProvision}) {
  return <div>
    {part.reason || (part.within!=null && part.demand!=null && <>{part.within} из {part.demand}
      {part.minutes!=null && <> за {indicatorValue({value:part.minutes,precision:2})} мин</>}</>)}
    {part.weight != null && <> · вес {indicatorValue({value:part.weight,precision:3})}</>}
    {!!part.estimated_count && <div>Вместимость оценили для {part.estimated_count} из {part.count} объектов</div>}
    {!!part.excluded_count && <div>Не учли {part.excluded_count} объектов. {part.exclusion_reason}</div>}
  </div>;
}

function Basis({item}: {item: Indicator}) {
  const {basis,period,origin} = item.details ?? {};
  const components = item.details?.components?.filter(part => !part.hidden);
  const known = components?.filter(part=>part.value!=null).length;
  const label = indicatorBasisLabel(item);
  const reason = item.value == null && !components?.length && item.reason;
  const description = origin === 'published' ? undefined : origin === 'derived' || origin === 'approximation'
    ? basis?.replace(/^Табл\..*?\.\s+/u,'').split(/(?<=\.)\s+(?=[А-ЯЁ])/u)[0]
    : basis;
  const method = components?.length ? description :
    description && !/Росстат|Петростат|Фонд развития|Табл\./iu.test(description) &&
    description.replace(/^Пешком до [a-z_]+, норматив /, 'Пешком за ');
  const content = (reason || period || method || !!components?.length) && <div>
    {reason && <div>{reason}</div>}
    {period && <Typography.Text type="secondary">{period}</Typography.Text>}
    {method && <div>{method}</div>}
    {components?.map(part=><div key={part.service}>
      <strong>{part.name}</strong> · {indicatorValue({value:part.value,precision:item.precision})}
      <ServiceDetails part={part} />
    </div>)}
  </div>;
  return <>
    {content && <span onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}>
      <Popover trigger={['hover', 'focus', 'click']} placement="top"
        styles={{root:{maxWidth:'min(360px, 90vw)', overflowWrap:'anywhere'}}} content={content}>
        <Button size="small" type="text" icon={<InfoCircleOutlined />}
          aria-label={reason ? 'Почему нет значения: '+item.name : 'Как рассчитано: '+item.name} />
      </Popover>
    </span>}
    {label && <Tag color="gold">{label}</Tag>}
    {known!=null && components && known<components.length && <Tag>{known} из {components.length}</Tag>}
  </>;
}

type Row = {id:string; section:string} | {id:string; item:Indicator; position:number};

function Profiles({groups, state}: {groups:SettlementGroup[]; state?:ScenarioState}) {
  const [selected,setSelected]=useState<string>();
  const current=groups.find(group=>group.id===selected) ?? groups[0];
  return current && <Space orientation="vertical" className="full-width">
    <Select aria-label="Социальная группа" className="full-width"
      options={groups.map(group=>({value:group.id,label:group.name}))}
      value={current.id} onChange={setSelected} />
    <Typology group={current} state={state} />
  </Space>;
}

export default function IndicatorPanel({items,selectedId,onSelect,mobile,grouping,typology,state}: Props) {
  const {token}=theme.useToken();
  const [query,setQuery]=useState('');
  const [collapsed,setCollapsed]=useState<string[]>([]);
  const sections=useMemo(()=>indicatorSections(items,grouping,query),[items,grouping,query]);
  const searching=!!query.trim();
  const profiles=!!typology?.length && !searching;
  const keys=sections.map(section=>section.name);
  if (profiles) keys.push('typology');
  const closed=keys.every(key=>collapsed.includes(key));
  const toggle=(name:string)=>setCollapsed(prev=>prev.includes(name) ? prev.filter(key=>key!==name) : [...prev,name]);
  const rows: Row[]=[];
  for (const section of sections) {
    if (!searching) rows.push({id:'section/'+section.name, section:section.name});
    if (searching || !collapsed.includes(section.name)) {
      for (const row of section.rows) rows.push({id:row.item.id,...row});
    }
  }
  const detailCell=(row:Row)=>'section' in row ? {colSpan:0} : {};
  return <div className="indicator-sections">
    <Flex className="indicator-tools" align="center" gap="small" style={{background:token.colorBgContainer}}>
      <Input allowClear prefix={<SearchOutlined style={{color:token.colorTextSecondary}} />}
        value={query} onChange={event=>setQuery(event.target.value)} placeholder="Найти показатель" aria-label="Поиск показателей" />
      {searching ? <Typography.Text type="secondary">{rows.length}</Typography.Text> :
        !!keys.length && <Button type="text" onClick={()=>setCollapsed(closed ? [] : keys)}>
          {closed ? 'Развернуть все' : 'Свернуть все'}
        </Button>}
    </Flex>
    <Table<Row> size="small" rowKey="id" pagination={false} tableLayout="fixed"
      dataSource={rows} locale={{emptyText:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Показатели не найдены" />}}
      columns={[
        {title:<span aria-label="№ показателя">№</span>, width:mobile ? 36 : 48,
          onCell:row=>'section' in row ? {colSpan:mobile ? 3 : 4,style:{padding:0,background:token.colorFillQuaternary}} : {},
          render:(_,row)=>'section' in row
            ? <Button type="text" block className="indicator-heading" aria-expanded={!collapsed.includes(row.section)}
                icon={collapsed.includes(row.section) ? <RightOutlined /> : <DownOutlined />}
                onClick={()=>toggle(row.section)}>{row.section}</Button>
            : <Typography.Text type="secondary">{row.position}</Typography.Text>},
        {title:state ? 'Сервис' : 'Название',onCell:detailCell,render:(_,row)=>'item' in row &&
          <>{row.item.name} <Basis item={row.item}/></>},
        {title:<span aria-label="Единица измерения">Ед. изм.</span>,hidden:mobile, width:100, onCell:detailCell,
          render:(_,row)=>!mobile && 'item' in row && <Typography.Text type="secondary">{row.item.unit}</Typography.Text>},
        {title:'Значение',width:mobile ? 94 : 120,align:'right',onCell:detailCell,
          render:(_,row)=>'item' in row && <>
            <Typography.Text strong={row.id===selectedId}>{indicatorValue(row.item)}</Typography.Text>
            {mobile && <div><Typography.Text type="secondary">{row.item.unit}</Typography.Text></div>}
          </>},
      ]}
      rowClassName={row=>row.id===selectedId ? 'ant-table-row-selected' : ''}
      onRow={row=>'item' in row && row.item.map?.available ? {
        onClick:()=>onSelect(row.item),
        onKeyDown:event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onSelect(row.item);}},
        tabIndex:0,'aria-selected':row.id===selectedId,style:{cursor:'pointer'},
      } : {}} />
    {profiles && <Collapse ghost size="small" activeKey={collapsed.includes('typology') ? [] : ['typology']}
      onChange={()=>toggle('typology')} items={[{key:'typology',label:'Типизация населенных пунктов по уровню поддержки типов времяпровождения',
        children:<Profiles groups={typology} state={state} />}]} />}
  </div>;
}
