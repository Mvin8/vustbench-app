import type { City, EnvironmentDetail } from './api';

export function projectCenter([west,south,east,north]:City['bounds']):[number,number] {
  return [(west+east)/2,(south+north)/2];
}

// Сетка повёрнута относительно карты, а её центр округлён до узла расчёта.
// Вписываем прямоугольник вокруг участка, сохраняя привязку всех четырёх углов растра.
export function detailBounds(project:City['bounds'], [nw,ne,se,sw]:EnvironmentDetail['coordinates']):City['bounds'] {
  const [x,y]=projectCenter(project);
  const dx=Math.min(x-Math.max(nw[0],sw[0]),Math.min(ne[0],se[0])-x);
  const dy=Math.min(y-Math.max(sw[1],se[1]),Math.min(nw[1],ne[1])-y);
  return [x-dx,y-dy,x+dx,y+dy];
}
