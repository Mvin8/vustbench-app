import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Drawer, Grid, Layout, Segmented, Space, Spin, Tabs, Typography } from 'antd';
import { BarChartOutlined } from '@ant-design/icons';
import CityMap from './CityMap';
import IndicatorPanel from './IndicatorPanel';
import ScenarioCriteriaPanel from './ScenarioCriteriaPanel';
import ScenarioPanel from './ScenarioPanel';
import TerritoryPanel from './TerritoryPanel';
import { api, errorMessage, isAbort, scenarioStates } from './api';
import type { City, CityIndicators, Indicator, IndicatorMap, RiskGroup, ScenarioBaseline, ScenarioLayer, ScenarioMap, ScenarioResult, ScenarioState } from './api';

const scenarioMapStyle = (layer: ScenarioLayer, state: ScenarioState): IndicatorMap => {
  const span = Math.max(layer.range[1] - layer.range[0], 0.001);
  const [min, max] = state === 'delta' ? layer.delta_range ?? [-span, span] : layer.range;
  return {
    available: true, layer: 'blocks', overview_layer: 'blocks', field: 'value',
    range: min < max ? [min, max] : [min, min + 1],
    colors: state === 'delta' ? ['#2166ac', '#f7f7f7', '#b2182b'] : layer.colors ?? ['#e6f4ff', '#69b1ff', '#003eb3'],
  };
};

export default function App() {
  const screens=Grid.useBreakpoint();
  const mobile=!screens.lg;
  const [drawerOpen,setDrawerOpen]=useState(false);
  const [city,setCity]=useState<City>();
  const [catalog,setCatalog]=useState<CityIndicators>({items:[]});
  const indicators=useMemo(()=>[...catalog.items,...(catalog.derived ?? [])],[catalog]);
  const [riskGroups,setRiskGroups]=useState<RiskGroup[]>();
  const [riskError,setRiskError]=useState<string>();
  const [activeTab,setActiveTab]=useState('territory');
  const [scenarioBaseline,setScenarioBaseline]=useState<ScenarioBaseline>();
  const [scenarioBlocks,setScenarioBlocks]=useState<string[]>([]);
  const [scenarioResult,setScenarioResult]=useState<ScenarioResult>();
  const [scenarioState,setScenarioState]=useState<ScenarioState>('scenario');
  const [scenarioLayer,setScenarioLayer]=useState<string>();
  const [selectedId,setSelectedId]=useState<string>();
  const [error,setError]=useState<string>();
  const [retry,setRetry]=useState(0);
  const scrollBody=useRef<HTMLDivElement>(null);
  const selected=indicators.find(item=>item.id===selectedId);
  const showingScenario=!!scenarioResult;
  const draftCity=useMemo<City | undefined>(()=>scenarioBaseline && ({
    name: scenarioBaseline.name, bounds: scenarioBaseline.bounds,
    building_count:0, blocks_count:0, population:0, data_version:scenarioBaseline.id,
  }),[scenarioBaseline]);
  const drafting=activeTab==='territory' && scenarioBaseline;
  const mapCity=drafting ? draftCity : scenarioResult?.city ?? city;
  const activeLayer=scenarioResult?.layers.find(layer=>layer.id===scenarioLayer);
  const displayedScenarioIndicators: Indicator[]=scenarioResult?.indicators.map(row=>{
    const definition=catalog.items.find(item=>item.id===row.id);
    const layer=scenarioResult.layers.find(item=>item.id===row.layer_id);
    const value=row[scenarioState];
    const parts = scenarioState === 'delta' ? undefined : row.source?.[scenarioState];
    return {
      details:parts?.components ? parts : undefined,
      id:row.id, name:definition?.name ?? row.name, number:row.number ?? definition?.number ?? '',
      groups:row.groups ?? definition?.groups ?? [], unit:row.unit ?? definition?.unit ?? '',
      precision:row.precision ?? definition?.precision ?? 3, scale:1,
      status:typeof value==='number' ? 'ready' : 'missing', value:typeof value==='number' ? value : null,
      is_synthetic:scenarioResult.is_synthetic, map:layer ? scenarioMapStyle(layer,scenarioState) : null,
      is_estimated:typeof value==='number' && row.estimated?.[scenarioState], run_id:null, reason:row.reason,
    };
  }) ?? [];
  const mapIndicator: Indicator | undefined = drafting ? undefined : scenarioResult
    ? activeLayer && {
      id:activeLayer.id, name:activeLayer.name, number:'', groups:[], unit:activeLayer.unit,
      precision:activeLayer.precision ?? 3, scale:1, status:'ready', value:null,
      is_estimated:displayedScenarioIndicators.find(row=>row.id===activeLayer.id)?.is_estimated,
      is_synthetic:scenarioResult.is_synthetic, map:scenarioMapStyle(activeLayer,scenarioState), run_id:null,
    }
    : selected;
  const scenarioMap: ScenarioMap | undefined = drafting ? {
    kind:'assignment', baselineId:drafting.id, selected:scenarioBlocks,
    onToggle:id=>setScenarioBlocks(previous=>previous.includes(id) ? previous.filter(block=>block!==id) : [...previous,id]),
  } : scenarioResult ? {
    kind:'result', resultId:scenarioResult.id, metricId:activeLayer?.id ?? '', state:scenarioState,
  } : undefined;

  useEffect(()=>{
    const controller=new AbortController();
    void api.riskProfile(controller.signal).then(({criteria})=>{
      if(controller.signal.aborted)return;
      setRiskGroups(criteria);
      setRiskError(undefined);
    }).catch(reason=>{
      if(!controller.signal.aborted)setRiskError(errorMessage(reason));
    });
    return ()=>controller.abort();
  },[retry]);

  useEffect(()=>{
    if(showingScenario)return;
    const controller=new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let hasCity=false;
    const update=async()=>{
      try {
        let result;
        if(!hasCity) {
          const [cityData,indicatorData]=await Promise.all([
            api.city(controller.signal),api.indicators(controller.signal),
          ]);
          if(controller.signal.aborted)return;
          setCity(cityData);
          hasCity=true;
          result=indicatorData;
        } else {
          result=await api.indicators(controller.signal);
        }
        if(controller.signal.aborted)return;
        setCatalog(result);
        const available=[...result.items,...(result.derived ?? [])];
        setSelectedId(previous=>{
          if(available.some(item=>item.id===previous && item.map?.available))return previous;
          return available.find(item=>item.map?.available)?.id;
        });
        setError(undefined);
      } catch(reason) {
        if(!isAbort(reason))setError(errorMessage(reason));
      } finally {
        if(!controller.signal.aborted)timer=setTimeout(update,5000);
      }
    };
    void update();
    return()=>{controller.abort();clearTimeout(timer);};
  },[retry,showingScenario]);

  const choose=(item: Indicator)=>{
    if(!item.map?.available)return;
    setSelectedId(item.id);
  };
  const resetScroll=()=>scrollBody.current?.scrollTo({top:0});
  const openScenario=(next?: ScenarioResult)=>{
    if(next?.id!==scenarioResult?.id) {
      setScenarioState('scenario');
      setScenarioLayer(next?.layers[0]?.id);
      setScenarioResult(next);
    }
    if(next) setActiveTab('criteria');
    resetScroll();
  };
  const panel=<div className="sidebar-content">
    <Tabs className="sidebar-tabs" activeKey={activeTab} onChange={key=>{setActiveTab(key);resetScroll();}}
      items={[{key:'territory',label:'Загрузка данных'},{key:'criteria',label:'Критерии'},
        {key:'indicators',label:'Показатели'}]} />
    <div ref={scrollBody} className="sidebar-scroll" aria-label="Содержимое вкладки">
      <div hidden={activeTab!=='criteria'}>
        {scenarioResult || riskGroups ? <ScenarioCriteriaPanel key={scenarioResult?.id} result={scenarioResult}
          criteria={scenarioResult?.criteria ?? riskGroups ?? []} state={scenarioState}
          derived={scenarioResult ? undefined : catalog.derived} onState={setScenarioState}
          layerId={scenarioResult ? scenarioLayer : selectedId} onLayer={scenarioResult ? setScenarioLayer : setSelectedId}
          onNavigate={resetScroll} />
          : riskError ? <Alert type="error" title={riskError}
            action={<Button size="small" onClick={()=>setRetry(value=>value+1)}>Повторить</Button>} /> : <Spin />}
      </div>
      <div hidden={activeTab!=='indicators'}>
        {scenarioResult ? <Space orientation="vertical" className="full-width" size="middle">
          <Segmented block aria-label="Состояние территории" options={scenarioStates} value={scenarioState} onChange={setScenarioState} />
          <IndicatorPanel key={scenarioResult.id} items={displayedScenarioIndicators} mobile={mobile}
            selectedId={scenarioResult.indicators.find(item=>item.layer_id===scenarioLayer)?.id}
            onSelect={item=>{const layer=scenarioResult.indicators.find(row=>row.id===item.id)?.layer_id;if(layer)setScenarioLayer(layer);}} />
        </Space> : <IndicatorPanel items={indicators} selectedId={selectedId} onSelect={choose} mobile={mobile} />}
      </div>
      <div hidden={activeTab!=='territory'}>
        <Space orientation="vertical" size="middle" className="full-width">
          <TerritoryPanel city={city} indicators={catalog.items} />
          <ScenarioPanel baseline={scenarioBaseline} onBaseline={baseline=>{setScenarioBaseline(baseline);setScenarioBlocks(baseline?.example_block_ids ?? []);}}
            blockIds={scenarioBlocks} onBlocks={setScenarioBlocks} result={scenarioResult} onResult={openScenario}
            onOpenMap={mobile ? ()=>setDrawerOpen(false) : undefined} />
          <Typography.Text type="secondary">Загрузка своих данных (в процессе)</Typography.Text>
        </Space>
      </div>
    </div>
  </div>;

  return <Layout className="app-layout">
    <Layout.Header className="app-header">
      <Typography.Title level={4} className="brand">VUStBench</Typography.Title>
      {mobile && <Button icon={<BarChartOutlined />} onClick={()=>setDrawerOpen(true)}>Оценки</Button>}
    </Layout.Header>
    {error && !scenarioMap && <Alert type="error" title={error} action={<Button size="small" onClick={()=>setRetry(value=>value+1)}>Повторить</Button>} />}
    <Layout className="app-body">
      <Layout.Content className="map-content">
        {mapCity ? <CityMap city={mapCity} indicator={mapIndicator} scenario={scenarioMap} />
          : !error && <div className="initial-state"><Spin /></div>}
      </Layout.Content>
      {!mobile && <Layout.Sider width={560} theme="light" className="app-sidebar">{panel}</Layout.Sider>}
      {mobile && <Drawer title="Оценки" placement="right" open={drawerOpen} onClose={()=>setDrawerOpen(false)}
        size={560} className="mobile-sidebar">{panel}</Drawer>}
    </Layout>
  </Layout>;
}
