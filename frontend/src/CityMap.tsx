import { useEffect, useRef, useState } from 'react';
import { Alert, Badge, Button, Card, Flex, Segmented, Space, Spin, Statistic, Tag, Typography } from 'antd';
import { AimOutlined, CloseOutlined, EnvironmentOutlined, GlobalOutlined } from '@ant-design/icons';
import * as maplibregl from 'maplibre-gl';
import mapWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { GeoJSONSource, Map as LibreMap } from 'maplibre-gl';
import { api, errorMessage, isAbort, scenarioStates } from './api';
import type { City, Indicator, LayerData, LayerName, ProfileInput, ScenarioMap, ServiceState } from './api';
import EnvironmentMap from './EnvironmentMap';
import { projectCenter } from './environmentBounds';
import { number } from './format';
import { changedBlocks, changedFeatures, changeScale, comparisonPrecision } from './indicatorCatalog';
import { criterionValue, effectValue, efficiencyTitle, metricTitle, pilotLabel, serviceBar, supportDelta } from './metric';

maplibregl.setWorkerUrl(mapWorkerUrl);
const empty: LayerData = { type: 'FeatureCollection', features: [] };
const detailZoom = 12;
const buildingZoom = 14;
const growthColor = '#139964';
const declineColor = '#df4a39';
const changeOpacity = 0.72;
const serviceColor = '#722ed1';
const defaultRadius:maplibregl.ExpressionSpecification = ['interpolate', ['linear'], ['zoom'], 7, 2, 12, 4, 17, 7];
const areaLayers = ['blocks-fill', 'buildings-fill', 'buildings-points'];

interface Props {
  city: City;
  indicator?: Indicator;
  scenario?: ScenarioMap;
}
interface Selection { kind: LayerName; properties: Record<string, unknown> }

function setData(map: LibreMap, source: string, data: LayerData) {
  (map.getSource(source) as GeoJSONSource | undefined)?.setData(data);
}

function fitCity(map: LibreMap, city: City, maxZoom: number, duration = 0) {
  const [west, south, east, north] = city.bounds;
  map.fitBounds([[west, south], [east, north]], {padding:{left:42,right:42,top:65,bottom:Math.min(220,Math.round(map.getContainer().clientHeight*.29))},duration,maxZoom});
}

function metric(value: unknown, indicator?: Indicator): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || !indicator) return '—';
  const scaled = value * indicator.scale;
  const formatted = scaled !== 0 && Math.abs(scaled) < 10 ** -Math.min(3,indicator.precision)
    ? criterionValue(scaled, indicator.precision)
    : new Intl.NumberFormat('ru-RU', {maximumFractionDigits: Math.min(3,indicator.precision)}).format(scaled);
  return `${formatted} ${indicator.unit}`.trim();
}

function serviceOption(input:ProfileInput|undefined,state:ServiceState) {
  const label=state==='baseline'?'Было':'Стало';
  const bar=input && serviceBar(input,state);
  const counts=input?.local?.[state];
  return {value:state,label:<Flex vertical gap={4} style={{paddingBlock:6}}>
    <Flex align="center" justify="space-between" gap={4} style={{fontVariantNumeric:'tabular-nums'}}>
      <span>{label}</span>
      {bar && counts && <Typography.Text type="secondary">
        {number(counts.supplied,3)} из {number(counts.demand,3)}
      </Typography.Text>}
      <strong>{bar && input?.[state]!=null ? criterionValue(input[state]) : '—'}</strong>
    </Flex>
    {bar && <div aria-hidden style={{width:bar.width+'%',height:9,borderRadius:3,overflow:'hidden',
      background:'repeating-linear-gradient(135deg,#ffccc7 0 3px,#ff7875 3px 5px)'}}>
      <div style={{width:bar.covered+'%',height:'100%',background:serviceColor}}/>
    </div>}
  </Flex>};
}

function ChangeLegend({stops,colors,signed}:{stops:number[];colors:string[];signed?:boolean}) {
  const zero = stops.indexOf(0);
  const ticks = stops.slice(zero + 1);
  const bar = (palette:string[]) => <div style={{height:8,borderRadius:4,opacity:changeOpacity,
    background:'linear-gradient(to right,'+palette.join(',')+')'}}/>;
  return <div style={{display:'grid',gridTemplateColumns:'auto 1fr',alignItems:'center',gap:'4px 10px'}}>
    <span>{signed ? '− Снижение' : zero ? 'Снижение' : 'Риск'}</span>
    {bar(zero ? colors.slice(0,zero).reverse() : colors.slice(1))}
    {zero > 0 && <><span>{signed ? '+ Рост' : 'Рост'}</span>{bar(colors.slice(zero+1))}</>}
    <span/>
    <Flex justify="space-between" style={{fontSize:12}}>
      {ticks.map(value=><span key={value}>{value<0.001?'0':value===1?'1':criterionValue(value)}</span>)}
    </Flex>
  </div>;
}

export default function CityMap({ city, indicator, scenario }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const mapRef = useRef<LibreMap | null>(null);
  const initialCenter = useRef<maplibregl.LngLatLike>([(city.bounds[0] + city.bounds[2]) / 2, (city.bounds[1] + city.bounds[3]) / 2]);
  const [readyMap, setReadyMap] = useState<LibreMap>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [truncated, setTruncated] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const [retry, setRetry] = useState(0);
  const [closeUp,setCloseUp] = useState(false);
  const [surfaceView,setSurfaceView] = useState<'auto'|'blocks'|'detail'>('auto');
  const projectBounds=scenario?.kind==='result' ? scenario.projectBounds : undefined;
  const [level, setLevel] = useState<'blocks' | 'buildings'>('blocks');
  useEffect(() => {
    if (!readyMap) return;
    const updateLevel = () => {
      setLevel(readyMap.getZoom() >= buildingZoom ? 'buildings' : 'blocks');
      setCloseUp(readyMap.getZoom() >= 15.5 && !!projectBounds &&
        readyMap.getBounds().contains(projectCenter(projectBounds)));
    };
    updateLevel();
    readyMap.on('moveend',updateLevel);
    return () => {readyMap.off('moveend',updateLevel);};
  }, [readyMap,projectBounds]);
  const dual = indicator?.map?.provision_levels;
  const showHomes = dual && level === 'buildings';
  const resultId = scenario?.kind === 'result' ? scenario.resultId : undefined;
  const view = indicator?.map?.available ? showHomes && scenario?.kind === 'result' && scenario.state === 'delta'
    ? {...indicator.map, range: [-1, 1] as [number, number]} : indicator.map : null;
  const viewKey = JSON.stringify(view);
  const maxFitZoom = scenario ? 17 : 12;
  const baselineId = scenario?.kind === 'baseline' ? scenario.baselineId : undefined;
  const blockId = scenario?.kind==='result' ? scenario.blockId : undefined;
  const blockValues = scenario?.kind === 'result' ? scenario.values : undefined;
  const projectBlocks = scenario?.kind === 'result' ? scenario.blocks : undefined;
  const overlay = scenario?.kind === 'result' ? scenario.overlay : undefined;
  const scenarioState = scenario?.kind === 'result' ? scenario.state : undefined;
  const cascade = !showHomes && scenario?.kind==='result' && scenario.cascade && blockValues
    ? changedBlocks(overlay ?? projectBlocks, blockValues) : undefined;
  const showChanges = !!cascade;
  const effectLayer = scenario?.kind==='result' && scenario.effectLayer;
  const riskLayer = scenario?.kind==='result' && scenario.riskLayer;
  const changeLayer = scenario?.kind==='result' && scenario.changeLayer;
  const axis = scenario?.kind==='result' ? scenario.axis : undefined;
  const service = scenario?.kind==='result' ? scenario.service : undefined;
  const serviceMode=!!service;
  const sources=service?.providers;
  const providers=service && sources?.[service.state];
  const providerPeak=Math.max(0,...Object.values(sources ?? {}).map(layer=>
    layer.features.reduce((peak,f)=>Math.max(peak,Number(f.properties.supplied)||0),0)));
  const projectSite = (blockId==='scope:assessment' || blockId==='scope:project') && (changeLayer || riskLayer);
  const physical = scenario?.kind==='result' && scenario.environmentDetail && projectSite
    ? indicator?.id==='environment:noise' ? 'noise' : indicator?.id==='environment:insolation' ? 'insolation' : undefined
    : undefined;
  const detailed = !!physical && (surfaceView==='detail' || (surfaceView==='auto' && closeUp));
  const buildings = !detailed && scenario?.kind === 'result' && !dual && (projectSite || (!blockId && scenarioState!=='baseline')) ? scenario.buildings : undefined;
  const changesOnly = !!blockId && !showHomes && !!(changeLayer || riskLayer || scenarioState==='delta');
  const cityBounds=scenario?.kind==='result' ? scenario.cityBounds : undefined;
  const focus=(bounds:City['bounds'])=>{
    if(!readyMap)return;
    setSelection(undefined);
    fitCity(readyMap,{...city,bounds},maxFitZoom,400);
  };

  const focusSurface=(zoom:number, duration=350)=>{
    if (!readyMap || !projectBounds) return;
    setSelection(undefined);
    readyMap.easeTo({center:projectCenter(projectBounds),zoom,duration,bearing:0,pitch:0});
  };

  useEffect(()=>{
    if(!readyMap || !serviceMode || !projectBounds)return;
    const bounds=new maplibregl.LngLatBounds(projectBounds);
    for (const layer of Object.values(sources ?? {})) for (const {geometry} of layer.features) {
      if (geometry.type==='Point') bounds.extend(geometry.coordinates as [number,number]);
    }
    const pad=Math.min(294,Math.round(readyMap.getContainer().clientHeight*.43));
    readyMap.fitBounds(bounds,{padding:{top:80,right:60,bottom:pad,left:48},maxZoom:17,duration:350});
  },[readyMap,serviceMode,sources,projectBounds]);

  useEffect(()=>{
    if (!readyMap) return;
    setData(readyMap,'project',projectBlocks ?? empty);
    readyMap.setFilter('project-outline', blockId && !blockId.startsWith('scope:')
      ? ['==',['get','id'],blockId] : null);
  },[readyMap,blockId,projectBlocks]);

  useEffect(()=>{
    setSelection(undefined);
  },[blockId,indicator?.id,axis,scenarioState,showHomes,detailed]);


  useEffect(() => {
    if (!container.current) return;
    let map: LibreMap;
    try {
      map = new maplibregl.Map({
        container: container.current,
        center: initialCenter.current,
        zoom: 9, minZoom: 0, maxZoom: 18,
        renderWorldCopies: false,
        attributionControl: false,
        style: {
          version: 8,
          sources: {
            osm: {type: 'raster', tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'], tileSize: 256,
              maxzoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a>'},
            blocks: {type: 'geojson', data: empty},
            project: {type: 'geojson', data: empty},
            buildings: {type: 'geojson', data: empty},
            neighbors: {type: 'geojson', data: empty},
            services: {type: 'geojson', data: empty},
          },
          layers: [
            {id: 'background', type: 'background', paint: {'background-color': '#f0f2f5'}},
            {id: 'osm', type: 'raster', source: 'osm', paint: {
              'raster-opacity': 0.7, 'raster-saturation': -1, 'raster-contrast': -0.1,
            }},
            // Mask the replaced buildings on the raster even when the project has zero change.
            {id: 'project-mask', type: 'fill', source: 'project', layout: {visibility:'none'},
              paint: {'fill-color':'#f2f2f2'}},
            {id: 'blocks-fill', type: 'fill', source: 'blocks', maxzoom: detailZoom,
              paint: {'fill-color': '#91caff', 'fill-opacity': 0.65, 'fill-outline-color': '#ffffff'}},
            {id: 'nearby-buildings', type: 'fill', source: 'neighbors', minzoom: buildingZoom,
              paint: {'fill-color':'#cbd0d6', 'fill-outline-color':'#828b96'}},
            {id: 'project-outline', type: 'line', source: 'project', layout: {visibility:'none'},
              paint: {'line-color': '#0958d9', 'line-width': 2}},
            {id: 'buildings-fill', type: 'fill', source: 'buildings', minzoom: detailZoom,
              paint: {'fill-color': '#4096ff', 'fill-opacity': 0.8}},
            {id: 'buildings-points', type: 'circle', source: 'buildings', minzoom: detailZoom,
              filter: ['==', ['geometry-type'], 'Point'], paint: {'circle-radius': 3, 'circle-color': '#4096ff'}},
            {id: 'services-circles', type: 'circle', source: 'services', paint: {
              'circle-radius': defaultRadius,
              'circle-color': serviceColor, 'circle-stroke-width': 1, 'circle-stroke-color': '#ffffff',
            }},
          ],
        },
      });
      mapRef.current = map;
      map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'top-right');
      map.addControl(new maplibregl.ScaleControl({unit: 'metric'}), 'bottom-left');
      map.addControl(new maplibregl.AttributionControl({compact: true}), 'bottom-right');
      map.on('style.load', () => setReadyMap(map));
      map.on('click', event => {
        const feature = map.queryRenderedFeatures(event.point, {layers: ['services-circles', ...areaLayers]})[0];
        if (!feature) {setSelection(undefined); return;}
        if (['services', 'buildings', 'blocks'].includes(feature.source)) {
          setSelection({kind: feature.source as LayerName, properties: feature.properties});
        }
      });
      for (const layer of ['services-circles', ...areaLayers]) {
        map.on('mouseenter', layer, () => {map.getCanvas().style.cursor = 'pointer';});
        map.on('mouseleave', layer, () => {map.getCanvas().style.cursor = '';});
      }
    } catch (reason) {setError(errorMessage(reason)); return;}
    const resize = new ResizeObserver(() => map.resize());
    resize.observe(container.current);
    return () => {resize.disconnect(); map.remove(); mapRef.current = null;};
  }, []);

  useEffect(() => {
    if (readyMap && mapRef.current === readyMap) {
      // The scenario panel changes width in the same render as the map bounds.
      readyMap.resize();
      if (physical && projectBounds) {
        focusSurface(Math.max(buildingZoom,readyMap.getZoom()),0);
      } else {
        setSurfaceView('auto');
        fitCity(readyMap, city, maxFitZoom);
      }
    }
  }, [readyMap, city, maxFitZoom, !!physical, projectBounds]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || map !== readyMap) return;
    let color: maplibregl.ExpressionSpecification | string = '#91caff';
    if (view) {
      const scale = showChanges ? changeScale : view;
      const field = showChanges ? 'delta' : view.field;
      const stops = scale.colors.flatMap((color, index) => [
        scale.stops?.[index] ?? view.range[0] + (view.range[1] - view.range[0]) * index / (scale.colors.length - 1), color,
      ]);
      const ramp = ['interpolate', ['linear'], ['to-number', ['get', field], 0], ...stops] as maplibregl.ExpressionSpecification;
      color = showChanges
        ? ['case', ['==', ['coalesce',['get',field],0],0], 'transparent', ramp]
        : ['case', ['==', ['get',field],null], '#bfbfbf', ramp];
    }
    map.setPaintProperty('blocks-fill', 'fill-color', color);
    map.setPaintProperty('blocks-fill', 'fill-outline-color', showChanges ? 'transparent'
      : changeLayer ? ['interpolate',['linear'],['zoom'],10,'rgba(255,255,255,0)',14,'#ffffff'] : '#ffffff');
    const buildingColor = buildings ? '#0958d9' : color;
    map.setLayoutProperty('blocks-fill', 'visibility', showHomes || detailed ? 'none' : 'visible');
    map.setLayoutProperty('project-mask', 'visibility', projectSite || serviceMode ? 'visible' : 'none');
    map.setLayoutProperty('project-outline', 'visibility', projectBlocks ? 'visible' : 'none');
    map.setPaintProperty('blocks-fill', 'fill-opacity', showChanges || view?.stops ? changeOpacity
      : serviceMode ? 1 : buildings && !blockValues ? 0.3 : 0.65);
    map.setPaintProperty('buildings-fill', 'fill-color', buildingColor);
    map.setPaintProperty('buildings-fill', 'fill-opacity', buildings ? 1 : 0.8);
    map.setPaintProperty('buildings-fill', 'fill-outline-color', buildings ? '#ffffff' : color);
    map.setPaintProperty('buildings-points', 'circle-color', buildingColor);
    map.setPaintProperty('services-circles', 'circle-color', view?.layer === 'services' ? color : serviceColor);
    map.setPaintProperty('services-circles','circle-radius',providerPeak>0
      ? ['max',3,['*',10,['sqrt',['/',['to-number',['get','supplied'],0],providerPeak]]]]
      : defaultRadius);
    const primary = scenario ? 'blocks' : view?.layer ?? 'buildings';
    const overview = view ? (view.overview_layer ?? view.layer) : 'blocks';
    for (const [layer, source] of [['blocks-fill', 'blocks'], ['buildings-fill', 'buildings'], ['buildings-points', 'buildings']] as const) {
      if (dual || buildings) map.setLayerZoomRange(layer, 0, 24);
      else map.setLayerZoomRange(layer, source === overview ? 0 : detailZoom, source === primary ? 24 : detailZoom);
    }
  }, [readyMap, viewKey, scenario?.kind, buildings, projectSite, blockId, blockValues, projectBlocks, showChanges, showHomes, changeLayer, serviceMode,providerPeak,detailed]);

  useEffect(() => {
    if (!readyMap || !buildings) return;
    setData(readyMap, 'buildings', buildings.scenario);
    setData(readyMap, 'services', !blockValues && buildings.services ? buildings.services : empty);
  },[readyMap,buildings,blockValues]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || map !== readyMap) return;
    let timer: ReturnType<typeof setTimeout>;
    let controller: AbortController | undefined;
    let requestId = 0;
    setSelection(undefined);
    setData(map,'blocks',empty);
    if (!buildings) {
      setData(map,'buildings',empty);
      setData(map,'services',providers ?? empty);
    }
    if (detailed) {
      setLoading(false);
      setError(undefined);
      setTruncated(false);
      return;
    }
    if (projectBlocks && scenarioState && !blockId) {
      const scope = blockValues && overlay ? overlay : projectBlocks;
      if (showHomes) setData(map, 'blocks', projectBlocks);
      else {
        setData(map, 'blocks', blockValues ? {
          ...scope,
          features: scope.features.filter(feature =>
            Object.hasOwn(blockValues, String(feature.properties.id ?? feature.id))
          ).map(feature => {
            const row = blockValues[String(feature.properties.id ?? feature.id)];
            return {...feature, properties: {...feature.properties, value: row?.[scenarioState] ?? null, delta: row?.delta ?? null}};
          }),
        } : projectBlocks);
        setError(undefined);
        setTruncated(false);
        setLoading(false);
        return;
      }
    }
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      const current = ++requestId;
      const bounds = map.getBounds();
      const zoom = map.getZoom();
      const layer: LayerName = dual ? level : zoom >= detailZoom ? (view?.layer ?? 'buildings') : (view ? (view.overview_layer ?? view.layer) : 'blocks');
      const params = new URLSearchParams({
        bbox: [Math.max(-180, bounds.getWest()), Math.max(-85, bounds.getSouth()), Math.min(180, bounds.getEast()), Math.min(85, bounds.getNorth())].map(v => v.toFixed(6)).join(','),
        zoom: zoom.toFixed(2),
      });
      if(axis!=null)params.set('axis',String(axis));
      setLoading(true);
      try {
        const names: LayerName[] = blockId && showHomes ? ['buildings'] : baselineId ? ['blocks'] : [...new Set([layer, ...(view?.overlays ?? [])])];
        const responses = await Promise.all(names.map(name => {
          const signal = controller!.signal;
          if (baselineId) return api.scenarioBlocks(baselineId, params, signal);
          if (blockId && resultId && scenarioState && indicator && name==='blocks')
            return api.scenarioLayer(resultId, indicator.id, scenarioState, params, signal);
          if (!view || !indicator) return api.layer(name, params, signal);
          if (resultId && scenarioState && showHomes) return api.scenarioBuildings(resultId, indicator.id, scenarioState, params, signal);
          return api.indicatorLayer(indicator.id, name, params, signal);
        }));
        if (controller.signal.aborted || current !== requestId) return;
        for (const name of ['blocks', 'buildings', 'services'] as LayerName[]) {
          if ((buildings && name!=='blocks') || (serviceMode && name==='services')) continue;
          if (!blockId && projectBlocks && showHomes && name === 'blocks') continue;
          const index = names.indexOf(name);
          const data=responses[index] ?? empty;
          if (serviceMode) {
            const ids=new Set(projectBlocks?.features.map(f=>f.properties.id));
            setData(map,name,{...data,features:data.features.filter(f=>ids.has(name==='blocks' ? f.properties.id : f.properties.block_id))});
          } else setData(map,name,name==='blocks' && changesOnly ? changedFeatures(data) : data);
        }
        setTruncated(responses.some(response => response.metadata?.truncated));
        setError(undefined);
      } catch (reason) {if (!isAbort(reason) && current === requestId) setError(errorMessage(reason));}
      finally {if (current === requestId) setLoading(false);}
    };
    const schedule = () => {
      clearTimeout(timer); controller?.abort(); ++requestId;
      timer = setTimeout(() => {void load();}, 200);
    };
    map.on('moveend', schedule); schedule();
    return () => {clearTimeout(timer); controller?.abort(); ++requestId; map.off('moveend', schedule);};
  }, [readyMap, indicator?.id, indicator?.run_id, axis, viewKey, retry, baselineId, blockValues, scenarioState, buildings, projectBlocks, overlay, resultId, level, showHomes, changesOnly, serviceMode, providers, detailed]);

  const showNeighbors = !detailed && projectSite && scenario?.kind==='result' && scenario.nearbyBuildings;
  useEffect(()=>{
    if (!readyMap) return;
    setData(readyMap,'neighbors',empty);
    if (!showNeighbors || !resultId) return;
    let request: AbortController | undefined;
    const load = async () => {
      request?.abort();
      const zoom = readyMap.getZoom();
      if (zoom < buildingZoom) return;
      const bounds = readyMap.getBounds();
      const params = new URLSearchParams({
        bbox: [bounds.getWest(),bounds.getSouth(),bounds.getEast(),bounds.getNorth()].join(','),
        zoom: String(zoom),
      });
      const {signal} = request = new AbortController();
      try {
        const data = await api.scenarioBuildings(resultId,'footprints','scenario',params,signal);
        if (!signal.aborted) setData(readyMap,'neighbors',data);
      } catch (reason) {if (!isAbort(reason)) setError(errorMessage(reason));}
    };
    void load();
    readyMap.on('moveend',load);
    return ()=>{request?.abort(); readyMap.off('moveend',load);};
  },[readyMap,resultId,showNeighbors,retry]);

  const levelSwitch = dual && <Segmented<'blocks' | 'buildings'> block size="small" aria-label="Уровень карты" value={level}
    options={[{value:'blocks',label:'Кварталы'},
      {value:'buildings',label:'Здания'}]}
    onChange={next => {
      setLevel(next);
      if (next === 'buildings' && readyMap && serviceMode && projectBounds) {
        focus(projectBounds);
      } else if (next === 'buildings' && readyMap && readyMap.getZoom() < buildingZoom) {
        if (scenario?.kind === 'result' && scenario.buildings && !blockId) {
          fitCity(readyMap, {...city, bounds:scenario.buildings.bounds}, 17, 350);
        } else readyMap.easeTo({zoom:buildingZoom, duration:350});
      }
    }} />;
  const properties = selection?.properties;
  const comparison = cascade && selection?.kind==='blocks' ? blockValues?.[String(properties?.id)] : undefined;
  return <div className="city-map">
    <div ref={container} className="map-canvas" role="region" aria-label={baselineId ? 'Карта кварталов' : 'Карта показателей территории'} />
    {projectBounds && cityBounds && <Flex vertical align="start" gap="small" className="map-zoom-actions">
      <Space.Compact>
        <Button icon={<EnvironmentOutlined/>} onClick={()=>physical ? focusSurface(16) : focus(projectBounds)}>Проект</Button>
        <Button icon={<GlobalOutlined/>} onClick={()=>{
          if (physical && surfaceView==='detail') {
            readyMap?.setMaxBounds(null);
            setSurfaceView('blocks');
          }
          focus(cityBounds);
        }}>Город</Button>
      </Space.Compact>
      {physical && <Segmented<typeof surfaceView> aria-label="Вид экологической карты"
        value={surfaceView} onChange={next=>{
          if (next==='detail' && readyMap) focusSurface(Math.max(16,readyMap.getZoom()),0);
          setSurfaceView(next);
        }} options={[
          {value:'auto',label:'Авто'}, {value:'blocks',label:'Кварталы'}, {value:'detail',label:'Детально'},
        ]}/>}
    </Flex>}
    <div className={projectBounds ? 'map-bottom-left' : 'map-top-left'} hidden={!!projectBounds && !!selection}>
      {service && indicator && <Card size="small" title={indicator.name}
        extra={<Button type="text" size="small" icon={<CloseOutlined />} aria-label="Закрыть слой сервиса"
          onClick={service.onClose}/>}>
        <Flex vertical gap="small">
          <Segmented<ServiceState> block orientation="vertical" aria-label="Сервисы квартала" value={service.state}
            styles={{label:{lineHeight:1.4}}}
            options={[serviceOption(service.input,'baseline'),serviceOption(service.input,'scenario')]} onChange={service.onState}/>
          {levelSwitch}
          {providers ? <Badge color={serviceColor} text={'Обслуживающие объекты · '+providers.features.length}/>
            : <Typography.Text type="secondary">Нет данных об объектах</Typography.Text>}
        </Flex>
      </Card>}
      {detailed && readyMap && resultId && physical && projectBounds && <EnvironmentMap key={resultId+physical}
        map={readyMap} resultId={resultId} metric={physical} project={projectBounds} manual={surfaceView==='detail'}/>}
      {!detailed && !service && indicator && view && <Card size="small">
        <Space orientation="vertical" size="small">
          <Typography.Text strong>{metricTitle(indicator)}{effectLayer ? ', '+indicator.unit : changeLayer && indicator.unit==='%' && ', %'}</Typography.Text>
          {levelSwitch}
          {cascade && <Space wrap>
            <Badge color={growthColor} text={'Рост · '+cascade.growth} />
            <Badge color={declineColor} text={'Снижение · '+cascade.decline} />
            <Badge color="#0958d9" text="Контур проекта" />
          </Space>}
          {scenarioState && !cascade && !riskLayer && !changeLayer && <Typography.Text type="secondary">{scenarioStates.find(item => item.value === scenarioState)?.label}</Typography.Text>}
          {!changeLayer && !riskLayer && indicator.is_pilot && <Tag color="gold">{pilotLabel}</Tag>}
          {cascade ? <ChangeLegend {...changeScale}/> : view.stops &&
            <ChangeLegend stops={view.stops} colors={view.colors} signed={effectLayer}/>}
          {changeLayer && <Flex vertical gap={4}>
            <Space wrap>
              <Badge color="#0958d9" text="Проект"/>
              {buildings?.services && <Badge color="#722ed1" text="Сервисы"/>}
              {loading && <Spin size="small"/>}
            </Space>
          </Flex>}
          {!cascade && !changeLayer && <Space wrap>
            {!view.stops && view.colors.map((color, index) => {
              const value = view.range[0] + (view.range[1] - view.range[0]) * index / (view.colors.length - 1);
              const prefix = view.capped && index === view.colors.length - 1 ? '≥ ' : '';
              return <Badge key={index} color={color} text={prefix + metric(value, indicator)} />;
            })}
            {changesOnly && <Badge color="#0958d9" text="Проект"/>}
            {changesOnly && <Typography.Text type="secondary">Только изменения</Typography.Text>}
            {!changesOnly && (projectBlocks || view.missing) && <Badge color="#bfbfbf" text="Нет данных" />}
            {loading && <Spin size="small" />}
          </Space>}
        </Space>
      </Card>}
      {buildings && !projectSite && !blockValues && <Card size="small">
        <Space orientation="vertical" size="small">
          <Badge color="#0958d9" text="Проектная застройка" />
          {!!buildings.services?.features.length &&
            <Badge color="#722ed1" text={`Сервисы проекта · ${buildings.services.features.length}`} />}
        </Space>
      </Card>}
      {truncated && <Alert type="info" title="Приблизьте карту, чтобы увидеть все объекты." />}
      {error && <Alert type="error" title="Не удалось загрузить карту" description={error}
        action={<Button size="small" onClick={() => setRetry(value => value + 1)}>Повторить</Button>} />}
    </div>
    {!projectBounds && <Button className="map-home" icon={<AimOutlined />} aria-label="Показать всю территорию"
      onClick={()=>focus(city.bounds)}/>}
    {selection && properties && <Card size="small" className="map-selection"
      title={selection.kind === 'services' ? 'Сервис' : selection.kind === 'blocks'
        ? 'Квартал '+String(properties.id ?? '').replace(/^block:/,'') : 'Здание'}
      extra={<Button type="text" size="small" icon={<CloseOutlined />} aria-label="Закрыть карточку" onClick={() => setSelection(undefined)} />}>
      <Flex vertical gap="small">
        {indicator && view && (selection.kind === view.layer || selection.kind === view.overview_layer) &&
          <Flex vertical gap={4}>
            {comparison ? <>
              <Typography.Text strong>{metricTitle(indicator)}</Typography.Text>
              {scenarioStates.map(({value,label})=>{
                const raw=comparison[value];
                const precision=comparisonPrecision(comparison.delta,indicator.precision);
                return <MapDetail key={value} label={label}
                  value={(value==='delta' && raw!=null && raw>0 ? '+' : '')+metric(raw,{...indicator,precision})} />;
              })}
            </> : <Statistic title={indicator.id === 'efficiency' ? efficiencyTitle
              : metricTitle(indicator).replace(/\s*\(\d+ из \d+ кварталов\)$/, '')}
              value={changeLayer && typeof properties.value==='number'
                ? effectLayer ? effectValue(properties.value) : supportDelta(properties.value) + (indicator.unit==='%' ? ' %' : '')
                : metric(properties[view.field], indicator)} />}
          </Flex>}
        {showHomes && selection.kind === 'buildings' && <MapDetail label="Здание" value={String(properties.id)} />}
        {showHomes && typeof properties.block_id === 'string' && <MapDetail label="Квартал" value={properties.block_id} />}
        {dual && typeof properties.demand === 'number' && properties.demand > 0 &&
          <MapDetail label="Удовлетворённый спрос" value={number(properties.supplied_demands_within,3)+' из '+number(properties.demand,3)} />}
        {selection.kind === 'buildings' && buildings && <>
          {typeof properties.name === 'string' && <Typography.Text strong>{properties.name}</Typography.Text>}
          <MapDetail label="Этажность" value={number(properties.number_of_floors, 1)} />
          <MapDetail label="Площадь застройки, м²" value={number(properties.footprint_area, 1)} />
          <MapDetail label="Поэтажная площадь, м²" value={number(properties.build_floor_area, 1)} />
          {buildings.services?.features
            .filter(f=>f.properties.building_id===properties.id)
            .map(({properties:p})=><MapDetail key={String(p.id)} label={String(p.name)}
              value={`${number(p.area, 1)} м² · вместимость ${number(p.capacity)}`} />)}
        </>}
        {view?.field !== 'population' && typeof properties.population === 'number' &&
          <MapDetail label="Население" value={number(properties.population)} />}
        {selection.kind === 'services' && <>
          {typeof properties.name === 'string' && <Typography.Text strong>{properties.name}</Typography.Text>}
          {typeof properties.area === 'number' && <MapDetail label="Площадь, м²" value={number(properties.area, 1)} />}
          {typeof properties.capacity==='number' && <MapDetail label="Вместимость" value={number(properties.capacity)} />}
          {service && typeof properties.supplied==='number' &&
            <MapDetail label="Покрыто спроса участка" value={criterionValue(properties.supplied)}/>}
          {properties.service_load != null && <MapDetail label="Загрузка" value={number(properties.service_load)} />}
          {properties.capacity_estimated === true && <Tag color="gold">Оценочная вместимость</Tag>}
        </>}
      </Flex>
    </Card>}
  </div>;
}

function MapDetail({label, value}: {label: string; value: string}) {
  return <Flex justify="space-between" wrap gap="small">
    <Typography.Text type="secondary">{label}</Typography.Text>
    <Typography.Text>{value}</Typography.Text>
  </Flex>;
}
