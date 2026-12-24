import type { BlockDetail, ProfileNode, CatalogRole, CityIndicators, Indicator, LayerData, ScenarioResult, ScenarioState } from './api';

// A hidden ID stays hidden even when the full register contains a role without a value.
export function workingIndicators(items: Indicator[], catalog: CatalogRole[] = []): Indicator[] {
  const hidden = new Set([...items, ...catalog].filter(row=>row.visible===false).map(row=>row.id));
  const values = new Map(items.filter(row=>!hidden.has(row.id)).map(row=>[row.id,row]));
  for (const role of catalog) {
    if (hidden.has(role.id)) continue;
    const item = values.get(role.id);
    if (item) values.set(role.id, {...item, dependencies:role.dependencies});
    else if (role.visible && role.dependencies.length) values.set(role.id, {
      ...role, groups:role.groups ?? [], precision:0, scale:1, status:'not_applicable', value:null, map:null, run_id:null,
    });
  }
  // Без реестра связей сохраняем доступные строки автономной модели.
  const rows = [...values.values()];
  return catalog.length || rows.some(row=>row.dependencies)
    ? rows.filter(row=>row.dependencies?.length)
    : rows;
}

export function cityIndicators(catalog: CityIndicators) {
  const derived = (catalog.derived ?? []).map(row=>row.status==='not_applicable' ? {...row, visible:false} : row);
  const rows=workingIndicators([...catalog.items, ...derived], catalog.assessment);
  if(!catalog.profile_services)return rows;
  const services=new Set(catalog.profile_services);
  return rows.filter(row=>!row.details?.components?.length ||
    row.details.components.every(part=>services.has(part.service)));
}

export function scenarioOverlay(result: ScenarioResult, layerId?: string) {
  if (layerId === 'expected_damage' && result.damage_blocks) return result.damage_blocks;
  return layerId && ['land_value', 'land_value_per_sqm', 'land_change_pct'].includes(layerId)
    ? result.land_blocks : result.blocks;
}

export function provisionCascade(result: ScenarioResult, layerId: string, state: ScenarioState) {
  if (result.block_ids || state==='baseline') return false;
  return layerId.startsWith('provision:') || result.indicators.some(row=>
    row.layer_id===layerId && row.definition?.result_field==='provision_ratio');
}

// Нуль остаётся нейтральным. Первый видимый оттенок обозначает знак даже при малой дельте.
const changeTolerance = 1e-12;

export function changedFeatures(layer:LayerData):LayerData {
  return {...layer,features:layer.features.filter(({properties:{value}})=>
    typeof value==='number' && Number.isFinite(value) && Math.abs(value)>changeTolerance)};
}

export function changedBlocks(geometry:ScenarioResult['blocks'], values:ScenarioResult['block_layers'][string]) {
  let growth = 0, decline = 0;
  for (const feature of geometry?.features ?? []) {
    const delta=values[String(feature.properties.id ?? feature.id)]?.delta;
    if (delta==null) continue;
    if (delta>0) growth++;
    if (delta<0) decline++;
  }
  return {growth,decline};
}

export function hasExternalEffect(result: ScenarioResult, layerId: string) {
  const values = result.block_layers[layerId];
  if (!values) return false;
  const project = new Set(result.passport.block_ids);
  return scenarioOverlay(result, layerId)?.features.some(feature => {
    const id = String(feature.properties.id ?? feature.id);
    const delta = values[id]?.delta;
    return !project.has(id) && delta != null && delta !== 0;
  }) ?? false;
}

export function comparisonPrecision(delta: unknown, precision: number) {
  if (typeof delta==='number' && delta!==0 && Math.abs(delta)<10 ** -precision) return 3;
  return Math.min(3,precision);
}

export function scenarioIndicators(result: ScenarioResult, catalog: CityIndicators, state: ScenarioState) {
  const definitions = new Map(catalog.items.map(item=>[item.id,item]));
  const roles = Object.entries(result.lineage?.indicators ?? {}).map(([id,row])=>({
    ...row,id,groups:row.groups ?? definitions.get(id)?.groups,
  }));
  const hasPopulation = result.indicators.some(i=>i.id==='indicator:16');
  const rows = result.indicators.map((row): Indicator=>{
    const definition = definitions.get(row.id);
    const layer = result.layers.find(item=>item.id===row.layer_id);
    const value = row[state];
    const parts = state === 'delta' ? undefined : row.source?.[state];
    const legacyVisible = (!row.id.startsWith('provision:') || !!row.number) && !(row.id==='population' && hasPopulation);
    return {
      visible:row.visible ?? result.lineage?.indicators[row.id]?.visible ?? legacyVisible,
      layer_id:row.layer_id, dependencies:row.dependencies, is_pilot:row.is_pilot,
      details:parts?.components || parts?.basis ? parts : parts?.is_estimated && typeof parts.source==='string'
        ? {basis:parts.source} : undefined,
      id:row.id, name:row.name ?? definition?.name ?? '', number:row.number ?? definition?.number ?? '',
      groups:row.groups ?? definition?.groups ?? [], unit:row.unit ?? definition?.unit ?? '',
      precision:comparisonPrecision(row.delta, row.precision ?? definition?.precision ?? 3), scale:1,
      status:typeof value==='number' ? 'ready' : 'missing', value:typeof value==='number' ? value : null,
      is_synthetic:result.is_synthetic, map:layer ? scenarioMapStyle(layer,state) : null,
      is_estimated:typeof value==='number' && row.estimated?.[state], run_id:null, reason:row.reason,
    };
  });
  return workingIndicators(rows, result.block_ids ? [] : roles).sort((a,b)=>a.number.localeCompare(b.number,'ru',{numeric:true}));
}

// Fixed breakpoints keep small changes legible and scenarios comparable.
const magnitude = [changeTolerance, 0.001, 0.005, 0.02, 0.1, 1];
const loss = ['#ffe3df','#ffc6be','#fa9286','#ee584e','#c41d32','#66001e'];
const gain = ['#dcf5e6','#afe8c8','#6ed5a2','#28b67d','#008550','#00442b'];
const neutral = '#f2f2f2';
export const changeScale = {
  stops: [...magnitude.map(value=>-value).reverse(), 0, ...magnitude],
  colors: [...loss.slice().reverse(), neutral, ...gain],
};
const riskScale = {stops:[0,...magnitude], colors:[neutral,...loss]};

export function scenarioMapStyle(layer: ScenarioResult['layers'][number], state: ScenarioState): NonNullable<Indicator['map']> {
  const detail = state === 'delta' ? !!layer.building_delta : !!layer.building_services?.[state]?.length;
  const supportChange = layer.id==='support_change' || layer.id.startsWith('change:');
  const ratioChange = supportChange || layer.id==='efficiency' || layer.id==='environment'
    || layer.id.startsWith('environment:') || (state==='delta' && (layer.id.startsWith('service:') || layer.id.startsWith('provision:')));
  const risk = state === 'scenario' && (layer.id==='social_damage' || layer.id==='investment' || layer.id.startsWith('risk:'));
  const landChange = state === 'scenario' && layer.id==='land_change_pct';
  const span = Math.max(layer.range[1] - layer.range[0], 0.001);
  const [min, max] = ratioChange ? [-1,1] as const : state === 'delta' ? layer.delta_range ?? [-span, span] : layer.range;
  return {
    available: true, layer: detail ? 'buildings' : 'blocks', overview_layer: 'blocks', field: 'value',
    provision_levels: detail,
    range: min < max ? [min, max] : [min, min + 1],
    ...(landChange ? {...changeScale, stops:changeScale.stops.map(value=>value*100)}
      : ratioChange || (risk && min<0) ? changeScale : risk ? riskScale : {
      colors:state === 'delta' ? ['#2166ac', '#f7f7f7', '#b2182b'] : layer.colors ?? ['#e6f4ff', '#69b1ff', '#003eb3'],
    }),
  };
}


export interface IndicatorSection {
  name: string;
  rows: {item: Indicator; position: number}[];
}

export function indicatorSections(items: Indicator[], grouping: Record<string, string[]> = {}, query = '') {
  const names = new Map(Object.entries(grouping).flatMap(([name, keys])=>keys.map(key=>[key,name] as const)));
  const sections = new Map<string, Indicator[]>(Object.keys(grouping).map(name=>[name,[]]));
  for (const item of items) {
    const first = item.groups[0];
    const name = first ? names.get(first.number || first.name) ?? first.name : 'Другие показатели';
    if (!sections.has(name)) sections.set(name, []);
    sections.get(name)!.push(item);
  }
  const normalize = (text: string)=>text.toLocaleLowerCase('ru').replaceAll('ё','е');
  const words = normalize(query.trim()).split(/\s+/);
  const output: IndicatorSection[] = [];
  let position = 0;
  for (const [name, entries] of sections) {
    entries.sort((a,b)=>Number(!a.number)-Number(!b.number) || a.number.localeCompare(b.number,'ru',{numeric:true}));
    const rows = entries.map(item=>({item, position:++position})).filter(({item, position})=>{
      const text = normalize(name+' '+item.name);
      return words.every(word=>text.includes(word) || String(position)===word);
    });
    if (rows.length) output.push({name,rows});
  }
  return output;
}

// Follow the evaluated group → axis → situation tree. A service can support several situations.
export function profileInputs(detail:BlockDetail, groupId:string, axis?:number) {
  const ids=new Set<string>();
  const visit=(node:ProfileNode)=>{
    if(node.children?.length)node.children.forEach(visit);
    else ids.add(node.id);
  };
  for(const group of detail.groups) {
    if(groupId && group.id!==groupId)continue;
    group.children.forEach((node,i)=>{if(axis==null || i===axis)visit(node);});
  }
  return detail.indicators.filter(item=>ids.has(item.id) && item.visible!==false &&
    (item.baseline!=null || item.scenario!=null));
}

export type SupportRow = ProfileNode & {view?:'all'|number; layer_id?:string|null};

export function supportRows(detail:BlockDetail, groupId:string, selected:'all'|'risk'|number, labels:string[]) {
  const group=detail.groups.find(row=>row.id===groupId);
  const rows:SupportRow[]=[{...(group ?? detail.support),id:'overall',view:'all',name:'Общий профиль'}];
  (group?.children ?? detail.axes).forEach((axis,i)=>{
    rows.push({...axis,id:'axis-'+i,name:labels[i]!,view:i});
    if(selected!==i)return;
    const services=profileInputs(detail,groupId,i).filter(item=>item.service)
      .sort((a,b)=>Math.abs(b.delta ?? 0)-Math.abs(a.delta ?? 0));
    for(const {id,name,baseline,scenario,delta,layer_id} of services)
      rows.push({id,name,baseline,scenario,delta,layer_id});
    if(!services.length)rows.push({id:'empty',name:'Нет данных об обеспеченности',baseline:null,scenario:null,delta:null});
  });
  return rows;
}
