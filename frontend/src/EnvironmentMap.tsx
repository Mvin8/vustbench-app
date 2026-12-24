import { useEffect, useState } from 'react';
import { Alert, Badge, Button, Card, Flex, Segmented, Slider, Spin, Typography } from 'antd';
import { CloseOutlined, PauseCircleOutlined, PlayCircleOutlined, SunOutlined } from '@ant-design/icons';
import type { ExpressionSpecification, ImageSource, Map, MapMouseEvent } from 'maplibre-gl';
import { api, errorMessage, type City, type EnvironmentDetail, type ServiceState } from './api';
import { detailBounds, projectCenter } from './environmentBounds';
import { number } from './format';

type Mode = 'ground' | 'buildings' | 'shadows';
type Props = {map:Map; resultId:string; metric:'noise'|'insolation'; project:City['bounds']; manual:boolean};
const noise = ['#4388a8','#64c6b8','#d7e597','#ffd264','#ff8848','#d53554','#762451'];
const sun = ['#30365e','#725584','#bf5970','#f68445','#ffbf48','#fff3a0'];
const shadow = ['#505b80','#ffe593'];
const clock = new Intl.DateTimeFormat('ru-RU',{hour:'2-digit',minute:'2-digit',timeZone:'Europe/Moscow'});

function raster(data:EnvironmentDetail, colors:string[], interval:number, frame?:string) {
  const image = new ImageData(data.size,data.size);
  const bytes = atob(frame ?? data.pixels);
  const palette = colors.map(color=>parseInt(color.slice(1),16));
  for (let i=0; i<data.size**2; i++) {
    const index = frame ? (bytes.charCodeAt(i>>3) >> (7-(i&7))) & 1
      : Math.floor((bytes.charCodeAt(i*2)+256*bytes.charCodeAt(i*2+1))/(10*interval));
    const rgb = palette[Math.min(index,palette.length-1)]!;
    image.data[i*4] = rgb>>16;
    image.data[i*4+1] = (rgb>>8)&255;
    image.data[i*4+2] = rgb&255;
    image.data[i*4+3] = 255;
  }
  return image;
}

export default function EnvironmentMap({map,resultId,metric,project,manual}:Props) {
  const solar = metric==='insolation';
  const [side,setSide] = useState<ServiceState>('scenario');
  const [mode,setMode] = useState<Mode>('ground');
  const [data,setData] = useState<EnvironmentDetail>();
  const [error,setError] = useState<string>();
  const [retry,setRetry] = useState(0);
  const [playing,setPlaying] = useState(false);
  const [time,setTime] = useState<number>();
  const [house,setHouse] = useState<Record<string,unknown>>();
  const buildings = mode==='buildings';
  const shadows = mode==='shadows';
  const colors = shadows ? shadow : solar ? sun : noise;
  const interval = solar ? buildings ? 1 : 2 : 5;
  const count = data?.times.length ?? 0;
  const index = Math.min(time ?? Math.floor(count/2),count-1);
  const unit = solar ? 'ч/день' : 'дБ';
  const houseLabel = solar ? 'Среднее по фасадам' : 'Шум в пределах 5 м от стен';

  useEffect(()=>{
    const controller=new AbortController();
    const {signal}=controller;
    const [lon,lat]=projectCenter(project);
    setHouse(undefined);
    setData(undefined);
    setError(undefined);
    api.environmentDetail(resultId,metric,side,lon,lat,signal)
      .then(layer=>{if(!signal.aborted)setData(layer);})
      .catch(reason=>{if(!signal.aborted)setError(errorMessage(reason));});
    return ()=>controller.abort();
  },[project,resultId,metric,side,retry]);

  useEffect(()=>{
    if (!data || !manual) return;
    map.setMaxBounds(detailBounds(project,data.coordinates));
    return ()=>{map.setMaxBounds(null);};
  },[map,project,data,manual]);

  useEffect(()=>{
    if (!playing || !count || !shadows) return;
    const timer=setInterval(()=>setTime(i=>((i ?? Math.floor(count/2))+1)%count),360);
    return ()=>clearInterval(timer);
  },[playing,count,shadows]);

  useEffect(()=>{
    if (!data) return;
    map.addSource('surface',{type:'image',coordinates:data.coordinates});
    map.addLayer({id:'surface',source:'surface',type:'raster',
      paint:{'raster-fade-duration':0,'raster-opacity':0.88}},'project-outline');
    map.addSource('houses',{type:'geojson',data:data.buildings});
    map.addLayer({id:'houses',source:'houses',type:'fill'},'project-outline');
    map.addLayer({id:'walls',source:'houses',type:'line',
      paint:{'line-color':'#333b52','line-width':0.8}},'project-outline');
    const select=(e:MapMouseEvent)=>setHouse(map.queryRenderedFeatures(e.point,{layers:['houses']})[0]?.properties);
    const enter=()=>{map.getCanvas().style.cursor='pointer';};
    const leave=()=>{map.getCanvas().style.cursor='';};
    map.on('click',select);
    map.on('mouseenter','houses',enter);
    map.on('mouseleave','houses',leave);
    return ()=>{
      map.off('click',select);
      map.off('mouseenter','houses',enter);
      map.off('mouseleave','houses',leave);
      if (!map.getLayer('walls')) return;
      leave();
      for(const id of ['walls','houses','surface'])map.removeLayer(id);
      map.removeSource('houses');
      map.removeSource('surface');
    };
  },[map,data]);

  useEffect(()=>{
    if (!data) return;
    const stops = colors.slice(1).flatMap((color,i)=>[data.low+(i+1)*interval,color]);
    const ramp = ['step',['to-number',['get','value']],colors[0],...stops] as ExpressionSpecification;
    map.setPaintProperty('houses','fill-color',buildings
      ? ['case',['==',['get','value'],null],'#bfbfbf',ramp] : '#f8fafc');
    map.setLayoutProperty('surface','visibility',buildings?'none':'visible');
    if (!buildings) (map.getSource('surface') as ImageSource).updateImage({
      image:raster(data,colors,interval,shadows?data.frames[index]:undefined),
    });
  },[map,data,buildings,shadows,colors,index,interval]);

  useEffect(()=>{
    if (!data) return;
    const selected:ExpressionSpecification=['==',['get','id'],String(house?.id ?? '')];
    map.setPaintProperty('walls','line-width',['case',selected,3,0.8]);
    map.setPaintProperty('walls','line-color',['case',selected,'#1677ff','#333b52']);
  },[map,data,house]);

  return <Card size="small">
    <Flex vertical gap="small">
      <Flex align="center" justify="space-between">
        <Typography.Text strong>{solar?'Инсоляция':'Шумовое воздействие'}{!shadows && ', '+unit}</Typography.Text>
        {!data && !error && <Spin size="small"/>}
      </Flex>
      <Segmented<ServiceState> block aria-label="Состояние застройки" options={[
        {value:'baseline',label:'Было'},{value:'scenario',label:'Стало'}]} value={side} onChange={setSide}/>
      <Segmented<Mode> block aria-label="Детализация карты" value={mode}
        onChange={value=>{setMode(value);setPlaying(false);}}
        options={[{value:'ground',label:solar?'Дворы':'Зоны шума'},{value:'buildings',label:'Здания'},
          ...(solar?[{value:'shadows' as const,label:'Тени',icon:<SunOutlined/>}]:[])]}/>
      {error && <Alert type="error" title={error} action={<Button onClick={()=>setRetry(i=>i+1)}>Повторить</Button>}/>}
      {data && (shadows ? <>
        <Flex justify="space-between">
          <Badge color={shadow[0]} text="Тень"/><Badge color={shadow[1]} text="Солнце"/>
          <Typography.Text>{new Date(data.date).toLocaleDateString('ru-RU',{day:'numeric',month:'long',timeZone:'Europe/Moscow'})}</Typography.Text>
        </Flex>
        <Flex align="center" gap="small">
          <Button type="text" shape="circle" aria-label={playing?'Пауза':'Движение солнца'}
            icon={playing?<PauseCircleOutlined/>:<PlayCircleOutlined/>} onClick={()=>setPlaying(!playing)}/>
          <Slider style={{flex:1}} aria-label="Время дня" aria-valuetext={clock.format(new Date(data.times[index]!))} min={0} max={count-1} value={index} tooltip={{open:false}}
            onChange={v=>{setTime(v);setPlaying(false);}}/>
          <Typography.Text strong>{clock.format(new Date(data.times[index]!))}</Typography.Text>
        </Flex>
      </> : <>
        {buildings && !house && <Typography.Text type="secondary">{houseLabel}</Typography.Text>}
        <Flex>{colors.map((color,i)=><div key={color} style={{flex:1}}>
          <div style={{background:color,height:9}}/>
          <Typography.Text style={{fontSize:12}}>{i===colors.length-1?'≥ ':''}{data.low+i*interval}</Typography.Text>
        </div>)}</Flex>
      </>)}
      {house && <Flex vertical>
        <Flex align="center" justify="space-between">
          <Typography.Text strong>Здание · {number(house.height_m,1)} м</Typography.Text>
          <Button size="small" type="text" aria-label="Закрыть карточку" icon={<CloseOutlined/>} onClick={()=>setHouse(undefined)}/>
        </Flex>
        <Flex justify="space-between">
          <Typography.Text>{houseLabel}</Typography.Text>
          <Typography.Text strong>{typeof house.value==='number'
            ? (!solar && house.value===data?.low?'≤ ':'')+number(house.value,2)+' '+unit : '—'}</Typography.Text>
        </Flex>
      </Flex>}
    </Flex>
  </Card>;
}
