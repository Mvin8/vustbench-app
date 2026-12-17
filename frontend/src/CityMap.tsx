import { useEffect, useRef, useState } from 'react';
import { Alert, Badge, Button, Card, Flex, Space, Spin, Statistic, Tag, Typography } from 'antd';
import { AimOutlined, CloseOutlined } from '@ant-design/icons';
import * as maplibregl from 'maplibre-gl';
import mapWorkerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import type { GeoJSONSource, Map as LibreMap } from 'maplibre-gl';
import { api, errorMessage, isAbort, scenarioStates } from './api';
import type { City, Indicator, LayerData, LayerName, ScenarioMap } from './api';
import { number } from './format';
import { criterionValue, metricTitle, provenanceLabel } from './metric';

maplibregl.setWorkerUrl(mapWorkerUrl);
const empty: LayerData = { type: 'FeatureCollection', features: [] };
const detailZoom = 12;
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
  map.fitBounds([[west, south], [east, north]], { padding: 45, duration, maxZoom });
}

function metric(value: unknown, indicator?: Indicator): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || !indicator) return '—';
  const scaled = value * indicator.scale;
  const formatted = scaled !== 0 && Math.abs(scaled) < 10 ** -indicator.precision
    ? criterionValue(scaled, indicator.precision)
    : new Intl.NumberFormat('ru-RU', {maximumFractionDigits: indicator.precision}).format(scaled);
  return `${formatted} ${indicator.unit}`.trim();
}

export default function CityMap({ city, indicator, scenario }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const mapRef = useRef<LibreMap | null>(null);
  const scenarioRef = useRef(scenario);
  const initialCenter = useRef<maplibregl.LngLatLike>([(city.bounds[0] + city.bounds[2]) / 2, (city.bounds[1] + city.bounds[3]) / 2]);
  const [readyMap, setReadyMap] = useState<LibreMap>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [truncated, setTruncated] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const [retry, setRetry] = useState(0);
  const view = indicator?.map?.available ? indicator.map : null;
  const viewKey = JSON.stringify(view);
  const provenance = indicator && provenanceLabel(indicator);
  const maxFitZoom = scenario ? 17 : 12;
  const baselineId = scenario?.kind === 'assignment' ? scenario.baselineId : undefined;
  const blockIds = scenario?.kind === 'assignment' ? scenario.selected : undefined;
  const blockValues = scenario?.kind === 'result' ? scenario.values : undefined;
  const buildings = scenario?.kind === 'result' ? scenario.buildings : undefined;
  const projectBlocks = scenario?.kind === 'result' ? scenario.blocks : undefined;
  const scenarioState = scenario?.kind === 'result' ? scenario.state : undefined;

  useEffect(() => {scenarioRef.current = scenario;}, [scenario]);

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
            buildings: {type: 'geojson', data: empty},
            services: {type: 'geojson', data: empty},
            original: {type: 'geojson', data: empty},
          },
          layers: [
            {id: 'background', type: 'background', paint: {'background-color': '#f0f2f5'}},
            {id: 'osm', type: 'raster', source: 'osm', paint: {
              'raster-opacity': 0.7, 'raster-saturation': -1, 'raster-contrast': -0.1,
            }},
            {id: 'blocks-fill', type: 'fill', source: 'blocks', maxzoom: detailZoom,
              paint: {'fill-color': '#91caff', 'fill-opacity': 0.65, 'fill-outline-color': '#ffffff'}},
            {id: 'project-outline', type: 'line', source: 'blocks', layout: {visibility:'none'},
              paint: {'line-color': '#0958d9', 'line-width': 2}},
            {id: 'buildings-fill', type: 'fill', source: 'buildings', minzoom: detailZoom,
              paint: {'fill-color': '#4096ff', 'fill-opacity': 0.8}},
            {id: 'buildings-points', type: 'circle', source: 'buildings', minzoom: detailZoom,
              filter: ['==', ['geometry-type'], 'Point'], paint: {'circle-radius': 3, 'circle-color': '#4096ff'}},
            {id: 'original-outline', type: 'line', source: 'original', paint: {
              'line-color': '#874d00', 'line-width': 2, 'line-dasharray': [3, 2],
            }},
            {id: 'services-circles', type: 'circle', source: 'services', paint: {
              'circle-radius': ['interpolate', ['linear'], ['zoom'], 7, 2, 12, 4, 17, 7],
              'circle-color': '#722ed1', 'circle-stroke-width': 1, 'circle-stroke-color': '#ffffff',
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
        const draft = scenarioRef.current;
        if (draft?.kind === 'assignment') {
          const id = feature.properties.id ?? feature.id;
          if (feature.source === 'blocks' && id !== undefined) draft.onToggle(String(id));
          return;
        }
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
    if (readyMap && mapRef.current === readyMap) fitCity(readyMap, city, maxFitZoom);
  }, [readyMap, city, maxFitZoom]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || map !== readyMap) return;
    let color: maplibregl.ExpressionSpecification | string = '#91caff';
    if (view) {
      const stops = view.colors.flatMap((color, index) => [
        view.range[0] + (view.range[1] - view.range[0]) * index / (view.colors.length - 1), color,
      ]);
      color = ['case', ['==', ['get', view.field], null], '#bfbfbf',
        ['interpolate', ['linear'], ['to-number', ['get', view.field], 0], ...stops],
      ] as unknown as maplibregl.ExpressionSpecification;
    }
    const blockColor: maplibregl.ExpressionSpecification | string = blockIds?.length
      ? ['match', ['to-string', ['get', 'id']], blockIds, '#0958d9', '#91caff'] : color;
    map.setPaintProperty('blocks-fill', 'fill-color', blockColor);
    const buildingColor = buildings ? (scenarioState === 'baseline' ? '#595959' : '#0958d9') : color;
    map.setLayoutProperty('project-outline', 'visibility', projectBlocks ? 'visible' : 'none');
    map.setPaintProperty('blocks-fill', 'fill-opacity', buildings && !blockValues ? 0.3 : 0.65);
    map.setPaintProperty('buildings-fill', 'fill-color', buildingColor);
    map.setPaintProperty('buildings-fill', 'fill-opacity', buildings && blockValues ? 0.48 : 0.8);
    map.setPaintProperty('buildings-fill', 'fill-outline-color', buildings ? '#ffffff' : color);
    map.setPaintProperty('buildings-points', 'circle-color', buildingColor);
    map.setPaintProperty('services-circles', 'circle-color', view?.layer === 'services' ? color : '#722ed1');
    const primary = scenario ? 'blocks' : view?.layer ?? 'buildings';
    const overview = view ? (view.overview_layer ?? view.layer) : 'blocks';
    for (const [layer, source] of [['blocks-fill', 'blocks'], ['buildings-fill', 'buildings'], ['buildings-points', 'buildings']] as const) {
      if (buildings) map.setLayerZoomRange(layer, 0, 24);
      else map.setLayerZoomRange(layer, source === overview ? 0 : detailZoom, source === primary ? 24 : detailZoom);
    }
  }, [readyMap, viewKey, scenario?.kind, blockIds, buildings, scenarioState, blockValues, projectBlocks]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || map !== readyMap) return;
    let timer: ReturnType<typeof setTimeout>;
    let controller: AbortController | undefined;
    let requestId = 0;
    setSelection(undefined);
    for (const source of ['blocks', 'buildings', 'services', 'original']) setData(map, source, empty);
    if (buildings) {
      setData(map, 'buildings', scenarioState === 'baseline' ? buildings.baseline : buildings.scenario);
      if (scenarioState === 'delta') setData(map, 'original', buildings.baseline);
      if (!blockValues && scenarioState !== 'baseline' && buildings.services) setData(map, 'services', buildings.services);
    }
    if (projectBlocks && scenarioState) {
      // Draw only the assignment geometry, even when the calculation includes neighbours.
      setData(map, 'blocks', blockValues ? {
        ...projectBlocks,
        features: projectBlocks.features.map(feature => {
          const row = blockValues[String(feature.properties.id ?? feature.id)];
          return {...feature, properties: {
            ...feature.properties, value: row?.[scenarioState] ?? null,
            is_estimated: row?.estimated?.[scenarioState] ?? false,
          }};
        }),
      } : projectBlocks);
      setError(undefined);
      setTruncated(false);
      setLoading(false);
      return;
    }
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      const current = ++requestId;
      const bounds = map.getBounds();
      const zoom = map.getZoom();
      const layer: LayerName = zoom >= detailZoom ? (view?.layer ?? 'buildings') : (view ? (view.overview_layer ?? view.layer) : 'blocks');
      const params = new URLSearchParams({
        bbox: [Math.max(-180, bounds.getWest()), Math.max(-85, bounds.getSouth()), Math.min(180, bounds.getEast()), Math.min(85, bounds.getNorth())].map(v => v.toFixed(6)).join(','),
        zoom: zoom.toFixed(2),
      });
      setLoading(true);
      try {
        const names: LayerName[] = baselineId ? ['blocks'] : [...new Set([layer, ...(view?.overlays ?? [])])];
        const responses = await Promise.all(names.map(name => {
          const signal = controller!.signal;
          if (baselineId) return api.scenarioBlocks(baselineId, params, signal);
          if (!view || !indicator) return api.layer(name, params, signal);
          return api.indicatorLayer(indicator.id, name, params, signal);
        }));
        if (controller.signal.aborted || current !== requestId) return;
        for (const name of ['blocks', 'buildings', 'services'] as LayerName[]) {
          const index = names.indexOf(name);
          setData(map, name, index >= 0 ? (responses[index] ?? empty) : empty);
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
  }, [readyMap, indicator?.id, indicator?.run_id, viewKey, retry, baselineId, blockValues, scenarioState, buildings, projectBlocks]);

  const properties = selection?.properties;
  return <div className="city-map">
    <div ref={container} className="map-canvas" role="region" aria-label={baselineId ? 'Карта выбора кварталов' : 'Карта показателей территории'} />
    <div className="map-top-left">
      {indicator && view && <Card size="small">
        <Space orientation="vertical" size="small">
          <Typography.Text strong>{metricTitle(indicator)}</Typography.Text>
          {scenarioState && <Typography.Text type="secondary">{scenarioStates.find(item => item.value === scenarioState)?.label}</Typography.Text>}
          {(provenance || indicator.is_estimated) && <Space wrap>
            {provenance && <Tag color="gold">{provenance}</Tag>}
            {indicator.is_estimated && <Tag color="gold">Есть оценочные значения</Tag>}
          </Space>}
          <Space wrap>
            {view.colors.map((color, index) => {
              const value = view.range[0] + (view.range[1] - view.range[0]) * index / (view.colors.length - 1);
              const prefix = view.capped && index === view.colors.length - 1 ? '≥ ' : '';
              return <Badge key={index} color={color} text={prefix + metric(value, indicator)} />;
            })}
            {(projectBlocks || view.missing) && <Badge color="#bfbfbf" text="Нет данных" />}
            {loading && <Spin size="small" />}
          </Space>
        </Space>
      </Card>}
      {buildings && !blockValues && <Card size="small">
        <Space orientation="vertical" size="small">
          {scenarioState !== 'scenario' && <Badge color={scenarioState==='delta' ? '#874d00' : '#595959'} text="Исходная застройка" />}
          {scenarioState !== 'baseline' && <Badge color="#0958d9" text="Проектная застройка" />}
          {scenarioState !== 'baseline' && !!buildings.services?.features.length &&
            <Badge color="#722ed1" text={`Сервисы проекта · ${buildings.services.features.length}`} />}
        </Space>
      </Card>}
      {baselineId && <Card size="small"><Space>Выбрано кварталов {blockIds?.length ?? 0}{loading && <Spin size="small" />}</Space></Card>}
      {truncated && <Alert type="info" title="Приблизьте карту, чтобы увидеть все объекты." />}
      {error && <Alert type="error" title="Не удалось загрузить карту" description={error}
        action={<Button size="small" onClick={() => setRetry(value => value + 1)}>Повторить</Button>} />}
    </div>
    <Button className="map-home" icon={<AimOutlined />} aria-label="Показать всю территорию"
      onClick={() => {if (mapRef.current) fitCity(mapRef.current, city, maxFitZoom, 500);}} />
    {selection && properties && <Card size="small" className="map-selection"
      title={selection.kind === 'services' ? 'Сервис' : selection.kind === 'blocks' ? 'Квартал' : 'Здание'}
      extra={<Button type="text" size="small" icon={<CloseOutlined />} aria-label="Закрыть карточку" onClick={() => setSelection(undefined)} />}>
      <Flex vertical gap="small">
        {indicator && view && (selection.kind === view.layer || selection.kind === view.overview_layer) &&
          <Flex vertical align="start" gap={4}>
            <Statistic title={metricTitle(indicator).replace(/\s*\(\d+ из \d+ кварталов\)$/, '')}
              value={metric(properties[view.field], indicator)} />
            {properties.is_estimated === true && <Tag color="gold">Оценочное значение</Tag>}
          </Flex>}
        {selection.kind === 'buildings' && buildings && <>
          {typeof properties.name === 'string' && <Typography.Text strong>{properties.name}</Typography.Text>}
          <MapDetail label="Этажность" value={number(properties.number_of_floors, 1)} />
          <MapDetail label="Площадь застройки, м²" value={number(properties.footprint_area, 1)} />
          <MapDetail label="Поэтажная площадь, м²" value={number(properties.build_floor_area, 1)} />
          {scenarioState !== 'baseline' && buildings.services?.features
            .filter(f=>f.properties.building_id===properties.id)
            .map(({properties:p})=><MapDetail key={String(p.id)} label={String(p.name)}
              value={`${number(p.area, 1)} м² · вместимость ${number(p.capacity)}`} />)}
        </>}
        {selection.kind === 'blocks' && properties.id !== undefined &&
          <MapDetail label="Квартал" value={String(properties.id)} />}
        {view?.field !== 'population' && typeof properties.population === 'number' &&
          <MapDetail label="Население" value={number(properties.population)} />}
        {selection.kind === 'services' && <>
          {typeof properties.name === 'string' && <Typography.Text strong>{properties.name}</Typography.Text>}
          {typeof properties.area === 'number' && <MapDetail label="Площадь, м²" value={number(properties.area, 1)} />}
          <MapDetail label="Вместимость" value={number(properties.capacity)} />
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
