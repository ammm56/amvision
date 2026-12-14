<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useImageViewerViewport } from '@/shared/ui/image-viewer/useImageViewerViewport'
import type { AnnotationObject, AnnotationSample, Category, Draft } from '../services/annotation.service'
import type { InteractivePromptPoint } from '../services/auto-annotation.service'
import { getImage } from '../services/annotation.service'
import { boxCorners, boxPoint, containsPoint, fitsImage, resizeFromCorner, translateBox, type Box, type Point } from '../services/oriented-box'
const props = withDefaults(
  defineProps<{
    job: string
    sample: AnnotationSample
    draft: Draft
    categories: Category[]
    category: number
    tool: 'select' | 'box' | 'pan' | 'point'
    readonly: boolean
    selected: string | null
    oriented?: boolean
    pointNames?: string[]
    skeleton?: [number, number][]
    pointIndex?: number
    preferPointIndex?: boolean
    hiddenIds?: string[]
    lockedIds?: string[]
    selectedIds?: string[]
    showCrosshair?: boolean
    showSkeleton?: boolean
    assistMode?: 'off' | 'point' | 'box'
    assistPoints?: InteractivePromptPoint[]
    assistBox?: [number, number, number, number] | null
    previewObjects?: AnnotationObject[]
    focusedPreviewId?: string
  }>(),
  {
    hiddenIds: () => [],
    lockedIds: () => [],
    selectedIds: () => [],
    showCrosshair: false,
    showSkeleton: true,
    assistMode: 'off',
    assistPoints: () => [],
    assistBox: null,
    previewObjects: () => [],
  },
)
const clone=<T,>(value:T):T=>JSON.parse(JSON.stringify(value)) as T
const emit=defineEmits<{change:[draft:Draft];select:[id:string|null];toggleSelect:[id:string];scale:[value:number];placed:[index:number];assistPoint:[point:InteractivePromptPoint];assistBox:[box:[number,number,number,number]]}>()
const host=ref<HTMLElement|null>(null), canvas=ref<HTMLCanvasElement|null>(null), image=ref<HTMLImageElement|null>(null), error=ref('')
const editing = ref(false)
const viewport = useImageViewerViewport({
  viewportRef: host,
  imageWidth: computed(() => props.sample.width),
  imageHeight: computed(() => props.sample.height),
  keepFitOnResize: true,
})
let controller:AbortController|undefined, url='', drawing:AnnotationObject|null=null
let hoverPoint:[number,number]|null=null
let drag:{start:Point;original:Draft;object:string;handle:number;pointOffset?:Point;snapped?:boolean}|null=null
let assistBoxDrag:{start:[number,number];current:[number,number]}|null=null
let lastLoadedUrl = ''
watch(
  [() => props.job, () => props.sample.id],
  async ([nextJob, nextSampleId], [prevJob, prevSampleId]) => {
    if (image.value && nextJob === prevJob && nextSampleId === prevSampleId && lastLoadedUrl === url && url) {
      return
    }
    controller?.abort()
    controller = new AbortController()
    const current = controller
    error.value = ''
    drag = null
    editing.value = false
    drawing = null
    assistBoxDrag = null
    try {
      const blob = await getImage(nextJob, nextSampleId, current.signal)
      if (current.signal.aborted) return
      const nextUrl = URL.createObjectURL(blob)
      const img = new Image()
      img.src = nextUrl
      try {
        await img.decode()
      } catch (decodeErr) {
        URL.revokeObjectURL(nextUrl)
        throw decodeErr
      }
      if (current.signal.aborted) {
        URL.revokeObjectURL(nextUrl)
        return
      }
      const previousUrl = url
      url = nextUrl
      lastLoadedUrl = nextUrl
      image.value = img
      if (previousUrl) URL.revokeObjectURL(previousUrl)
      await nextTick()
      viewport.fitImage()
      paint()
    } catch (e) {
      if (!current.signal.aborted) error.value = (e as Error).message
    }
  },
  { immediate: true },
)
watch(
  [
    () => props.draft,
    () => props.selected,
    () => props.selectedIds,
    () => props.lockedIds,
    () => props.showCrosshair,
    () => props.categories,
    () => props.hiddenIds,
    () => props.showSkeleton,
    () => props.pointIndex,
    () => props.assistMode,
    () => props.assistPoints,
    () => props.assistBox,
    () => props.previewObjects,
    () => props.focusedPreviewId,
    viewport.scale,
    viewport.offsetX,
    viewport.offsetY,
    viewport.viewportWidth,
    viewport.viewportHeight,
  ],
  () => {
    paint()
    emit('scale', viewport.scale.value)
  },
  { deep: true, flush: 'post' },
)
onBeforeUnmount(()=>{controller?.abort();if(url)URL.revokeObjectURL(url)})
function paint(){
  const element=canvas.value, img=image.value;if(!element)return
  const width=viewport.viewportWidth.value,height=viewport.viewportHeight.value,dpr=window.devicePixelRatio||1
  element.width=Math.round(width*dpr);element.height=Math.round(height*dpr)
  const ctx=element.getContext('2d');if(!ctx)return
  ctx.scale(dpr,dpr);ctx.clearRect(0,0,width,height)
  const origin=viewport.sourceToViewport(0,0),scale=viewport.scale.value
  if(img)ctx.drawImage(img,origin.x,origin.y,props.sample.width*scale,props.sample.height*scale)
  const hidden=new Set(props.hiddenIds)
  const locked=new Set(props.lockedIds)
  const multiSelected=new Set(props.selectedIds)
  const sourceObjects=drawing?[...props.draft.objects.filter(o=>o.id!==drawing!.id),drawing]:props.draft.objects
  const objects=sourceObjects.filter(o=>!hidden.has(o.id)||o.id===drawing?.id)
  for(const obj of objects){
    const isPrimary=obj.id===props.selected
    const isMulti=multiSelected.has(obj.id)
    const isLocked=locked.has(obj.id)
    const category=props.categories.find(c=>c.id===obj.category_id), color=category?.color??'#3385ff'
    ctx.strokeStyle=color;ctx.lineWidth=isPrimary||isMulti?2.5:2;ctx.fillStyle=color
    if(obj.bbox){const vertices=boxCorners(obj.bbox,obj.rotation).map(([x,y])=>viewport.sourceToViewport(x,y))
      const p=vertices[0]!;ctx.save()
      if(isLocked)ctx.setLineDash([5,3])
      ctx.beginPath();ctx.moveTo(p.x,p.y)
      for(const corner of vertices.slice(1))ctx.lineTo(corner.x,corner.y)
      ctx.closePath()
      if(isMulti){ctx.save();ctx.globalAlpha=0.14;ctx.fill();ctx.restore()}
      ctx.stroke()
      ctx.restore()
      const baseLabel=category?.name??'', label=isLocked?`${baseLabel} 🔒`:baseLabel
      ctx.font='12px sans-serif';const length=ctx.measureText(label).width+10
      const labelY=p.y<22?p.y:p.y-20
      ctx.fillStyle=color;ctx.fillRect(p.x,labelY,length,20);ctx.fillStyle='#fff';ctx.fillText(label,p.x+5,labelY+14)
      if(isPrimary&&!props.readonly&&!isLocked&&multiSelected.size<=1){
        for(const point of vertices){ctx.fillStyle='#fff';ctx.fillRect(point.x-4,point.y-4,8,8);ctx.strokeStyle=color;ctx.strokeRect(point.x-4,point.y-4,8,8)}
        if(props.oriented){
          const mid=viewport.sourceToViewport(...boxPoint(obj.bbox,obj.rotation,0,-obj.bbox[3]/2))
          const handle=viewport.sourceToViewport(...rotationHandle(obj.bbox,obj.rotation))
          const center=viewport.sourceToViewport(...boxPoint(obj.bbox,obj.rotation,0,0))
          const snapped=drag?.handle===4&&drag.snapped
          ctx.save()
          if(snapped)ctx.strokeStyle='#10b981'
          ctx.beginPath();ctx.moveTo(mid.x,mid.y);ctx.lineTo(handle.x,handle.y);ctx.stroke()
          ctx.fillStyle=snapped?'#10b981':'#fff';ctx.beginPath();ctx.arc(handle.x,handle.y,6,0,2*Math.PI);ctx.fill();ctx.stroke()
          ctx.beginPath();ctx.moveTo(center.x-4,center.y);ctx.lineTo(center.x+4,center.y);ctx.moveTo(center.x,center.y-4);ctx.lineTo(center.x,center.y+4);ctx.stroke()
          const angle=`${Number(obj.rotation.toFixed(1))}°`, labelWidth=ctx.measureText(angle).width+10
          const labelX=Math.max(0,Math.min(width-labelWidth,handle.x+10)), labelY=Math.max(0,Math.min(height-18,handle.y-9))
          ctx.fillStyle='rgba(15,23,42,0.82)';ctx.fillRect(labelX,labelY,labelWidth,18)
          ctx.fillStyle='#fff';ctx.fillText(angle,labelX+5,labelY+13)
          ctx.restore()
        }
      }
    }
    for(const polygon of obj.polygons){ctx.beginPath();for(let i=0;i<polygon.length;i+=2){const p=viewport.sourceToViewport(polygon[i]!,polygon[i+1]!);if(i===0)ctx.moveTo(p.x,p.y);else ctx.lineTo(p.x,p.y)}ctx.closePath();ctx.stroke()}
    if(obj.keypoints.length){
      if(props.showSkeleton){
        for(const [a,b] of props.skeleton??[]){
          const left=obj.keypoints[a],right=obj.keypoints[b]
          if(!left?.[2]||!right?.[2])continue
          const start=viewport.sourceToViewport(left[0],left[1]),end=viewport.sourceToViewport(right[0],right[1])
          ctx.beginPath();ctx.moveTo(start.x,start.y);ctx.lineTo(end.x,end.y);ctx.stroke()
        }
      }
      obj.keypoints.forEach(([x,y,visibility],i)=>{
        if(!visibility)return
        const point=viewport.sourceToViewport(x,y)
        ctx.save();ctx.fillStyle=color;ctx.setLineDash(visibility===1?[3,2]:[])
        ctx.beginPath();ctx.arc(point.x,point.y,5,0,2*Math.PI)
        if(visibility===2)ctx.fill()
        ctx.stroke()
        if(isPrimary){
          ctx.font='12px sans-serif'
          ctx.fillText(`P${String(i+1).padStart(2,'0')}`,point.x+9,point.y-5)
          if(i===props.pointIndex){
            ctx.setLineDash([]);ctx.strokeStyle='#10b981';ctx.lineWidth=2
            ctx.beginPath();ctx.arc(point.x,point.y,8,0,2*Math.PI);ctx.stroke()
          }
        }
        ctx.restore()
      })
    }
  }
  if(props.previewObjects.length){
    ctx.save();ctx.setLineDash([6,4]);ctx.lineWidth=2.5;ctx.strokeStyle='#0ea5e9';ctx.fillStyle='rgba(14,165,233,0.18)'
    for(const obj of props.previewObjects){
      ctx.save()
      const focused = props.focusedPreviewId === obj.id
      if (props.focusedPreviewId) {
        ctx.strokeStyle = props.categories.find(c => c.id === obj.category_id)?.color || '#0ea5e9'
        ctx.setLineDash([])
        ctx.globalAlpha = focused ? 1 : 0.45
      }
      if(obj.bbox){const vs=boxCorners(obj.bbox,obj.rotation).map(([x,y])=>viewport.sourceToViewport(x,y))
        ctx.beginPath();ctx.moveTo(vs[0]!.x,vs[0]!.y);for(const c of vs.slice(1))ctx.lineTo(c.x,c.y);ctx.closePath();ctx.fill();ctx.stroke()}
      if (props.showSkeleton && focused) {
        for (const [a,b] of props.skeleton ?? []) {
          const left=obj.keypoints[a], right=obj.keypoints[b]
          if (!left?.[2] || !right?.[2]) continue
          const start=viewport.sourceToViewport(left[0],left[1]), end=viewport.sourceToViewport(right[0],right[1])
          ctx.beginPath(); ctx.moveTo(start.x,start.y); ctx.lineTo(end.x,end.y); ctx.stroke()
        }
      }
      obj.keypoints?.forEach(([x,y,visibility],i)=>{
        if (!visibility) return
        const pt=viewport.sourceToViewport(x,y)
        ctx.fillStyle=ctx.strokeStyle
        ctx.beginPath();ctx.arc(pt.x,pt.y,4,0,Math.PI*2)
        if (visibility===2) ctx.fill()
        ctx.stroke()
        if (focused) { ctx.font='12px sans-serif'; ctx.fillText(String(i+1),pt.x+6,pt.y-5) }
      })
      ctx.restore()
    }
    ctx.restore()
  }
  const activeBox=assistBoxDrag?[Math.min(assistBoxDrag.start[0],assistBoxDrag.current[0]),Math.min(assistBoxDrag.start[1],assistBoxDrag.current[1]),Math.max(assistBoxDrag.start[0],assistBoxDrag.current[0]),Math.max(assistBoxDrag.start[1],assistBoxDrag.current[1])]:props.assistBox
  if(activeBox){
    const tl=viewport.sourceToViewport(activeBox[0],activeBox[1]), br=viewport.sourceToViewport(activeBox[2],activeBox[3])
    ctx.save();ctx.setLineDash([4,3]);ctx.lineWidth=2;ctx.strokeStyle='#10b981';ctx.strokeRect(tl.x,tl.y,br.x-tl.x,br.y-tl.y);ctx.restore()
  }
  for(const pt of props.assistPoints){
    const vp=viewport.sourceToViewport(pt.x,pt.y)
    ctx.save();ctx.fillStyle=pt.label==='positive'?'#10b981':'#ef4444';ctx.strokeStyle='#ffffff';ctx.lineWidth=2
    ctx.beginPath();ctx.arc(vp.x,vp.y,6,0,2*Math.PI);ctx.fill();ctx.stroke()
    ctx.fillStyle='#ffffff';ctx.font='bold 11px sans-serif';ctx.textAlign='center';ctx.textBaseline='middle'
    ctx.fillText(pt.label==='positive'?'+':'-',vp.x,vp.y+0.5);ctx.restore()
  }
  if(props.showCrosshair&&hoverPoint){
    const vp=viewport.sourceToViewport(hoverPoint[0],hoverPoint[1])
    ctx.save();ctx.setLineDash([4,4]);ctx.lineWidth=1;ctx.strokeStyle='rgba(59,130,246,0.85)'
    ctx.beginPath();ctx.moveTo(0,vp.y);ctx.lineTo(width,vp.y);ctx.moveTo(vp.x,0);ctx.lineTo(vp.x,height);ctx.stroke()
    const coord=`${Math.round(hoverPoint[0])}, ${Math.round(hoverPoint[1])}`
    ctx.font='11px sans-serif';const tw=ctx.measureText(coord).width+10
    const tx=Math.min(width-tw-4,vp.x+10), ty=vp.y>24?vp.y-22:vp.y+10
    ctx.setLineDash([]);ctx.fillStyle='rgba(15,23,42,0.82)';ctx.fillRect(tx,ty,tw,18)
    ctx.fillStyle='#f8fafc';ctx.fillText(coord,tx+5,ty+13)
    ctx.restore()
  }
}
function rotationHandle(box: Box, angle: number): Point {
  return boxPoint(box, angle, 0, -box[3]/2-24/viewport.scale.value)
}
function rawPoint(event: PointerEvent): Point {
  const bounds=host.value!.getBoundingClientRect(),origin=viewport.sourceToViewport(0,0)
  return [(event.clientX-bounds.left-origin.x)/viewport.scale.value,(event.clientY-bounds.top-origin.y)/viewport.scale.value]
}
function constrainPoint([x,y]:Point):Point {
  return [Math.max(0,Math.min(props.sample.width,x)),Math.max(0,Math.min(props.sample.height,y))]
}
function point(event:PointerEvent):Point { return constrainPoint(rawPoint(event)) }
function down(e:PointerEvent){
  if(!image.value)return
  if(props.assistMode!=='off'&&!props.readonly&&props.tool!=='pan'){
    const p=point(e)
    if(props.assistMode==='point'&&(e.button===0||e.button===2)){
      const label=e.button===2||e.altKey?'negative':'positive'
      emit('assistPoint',{x:p[0],y:p[1],label})
      return
    }
    if(props.assistMode==='box'&&e.button===0){
      canvas.value?.setPointerCapture(e.pointerId)
      assistBoxDrag={start:p,current:p}
      paint()
      return
    }
  }
  if(e.button!==0)return
  if(props.tool==='pan'){viewport.startPan(e);return}
  const p=point(e)
  if(props.readonly)return
  const raw=rawPoint(e)
  canvas.value?.setPointerCapture(e.pointerId)
  if(props.tool==='box'){
    drawing={id:crypto.randomUUID(),category_id:props.category,bbox:[p[0],p[1],0,0],polygons:[],rle:null,keypoints:(props.pointNames??[]).map(()=>[0,0,0]),rotation:0}
    drag={start:p,original:clone(props.draft),object:drawing.id,handle:-2};emit('select',drawing.id)
  }else if(props.tool==='point'){
    const selected=props.draft.objects.find(o=>o.id===props.selected)
    if(!selected || !selected.keypoints.length || props.lockedIds.includes(selected.id) || props.hiddenIds.includes(selected.id))return
    const hit=selected.keypoints.findIndex(([x,y,v])=>v>0&&Math.hypot(x-raw[0],y-raw[1])<=7/viewport.scale.value)
    const requested=props.pointIndex??0
    const index=props.preferPointIndex||!selected.keypoints[requested]?.[2]||hit<0?requested:hit
    if(index<0||index>=selected.keypoints.length)return
    drawing=clone(selected)
    const [x,y,visibility]=drawing.keypoints[index]!
    const pointOffset:Point=hit===index?[x-raw[0],y-raw[1]]:[0,0]
    if(hit!==index)drawing.keypoints[index]=[p[0],p[1],visibility||2]
    drag={start:raw,original:clone(props.draft),object:selected.id,handle:index+5,pointOffset}
  }else{
    const tolerance=8/viewport.scale.value
    const hidden=new Set(props.hiddenIds)
    const locked=new Set(props.lockedIds)
    const selected=props.draft.objects.find(o=>o.id===props.selected)
    const canDragHandles=selected&&!hidden.has(selected.id)&&!locked.has(selected.id)&&props.selectedIds.length<=1
    const handles=canDragHandles&&selected?.bbox?boxCorners(selected.bbox,selected.rotation):[]
    if(canDragHandles&&props.oriented && selected?.bbox)handles.push(rotationHandle(selected.bbox,selected.rotation))
    const handle=handles.findIndex(c=>Math.hypot(c[0]-raw[0],c[1]-raw[1])<tolerance)
    const object=handle>=0?selected:[...props.draft.objects].reverse().find(o=>!hidden.has(o.id)&&o.bbox&&containsPoint(o.bbox,o.rotation,raw))
    if(e.shiftKey&&object&&handle<0){
      emit('toggleSelect',object.id)
      paint();return
    }
    emit('select',object?.id??null)
    if(object&&!locked.has(object.id)){drawing=clone(object);drag={start:raw,original:clone(props.draft),object:object.id,handle}}
  }
  editing.value = !!drag
  paint()
}
function move(e:PointerEvent){
  const p=point(e)
  hoverPoint=p
  if(assistBoxDrag){assistBoxDrag.current=p;paint();return}
  if(!drag||!drawing?.bbox){if(props.showCrosshair)paint();return}
  if(drag.handle===-2){drawing.bbox=[Math.min(p[0],drag.start[0]),Math.min(p[1],drag.start[1]),Math.abs(p[0]-drag.start[0]),Math.abs(p[1]-drag.start[1])]}
  else{const original=drag.original.objects.find(o=>o.id===drag!.object)!.bbox!
    if(drag.handle>=5){
      const index=drag.handle-5
      const [x,y]=rawPoint(e),[dx,dy]=drag.pointOffset??[0,0]
      drawing.keypoints[index]=[...constrainPoint([x+dx,y+dy]),drawing.keypoints[index]![2]]
    } else if(drag.handle===4){
      const [x,y]=rawPoint(e)
      let angle=Math.atan2(y-original[1]-original[3]/2,x-original[0]-original[2]/2)*180/Math.PI+90
      if(e.shiftKey)angle=Math.round(angle/15)*15
      const fits=fitsImage(original,angle,props.sample.width,props.sample.height)
      drag.snapped=e.shiftKey&&fits
      if(fits)drawing.rotation=(angle+540)%360-180
    } else if(drag.handle>=0){
      const resized=resizeFromCorner(original,drawing.rotation,drag.handle,p)
      if(fitsImage(resized,drawing.rotation,props.sample.width,props.sample.height))drawing.bbox=resized
    } else {
      const moved=translateBox(original,drawing.rotation,drag.start,p,props.sample.width,props.sample.height)
      const dx=moved[0]-original[0],dy=moved[1]-original[1]
      const points=drag.original.objects.find(o=>o.id===drag!.object)!.keypoints
      const next=points.map(([x,y,v]):[number,number,number]=>v?[x+dx,y+dy,v]:[x,y,v])
      if(next.every(([x,y,v])=>!v||(x>=0&&x<=props.sample.width&&y>=0&&y<=props.sample.height))){
        drawing.bbox=moved;drawing.keypoints=next
      }
    }
  }paint()
}
function up(event: PointerEvent){
  if(assistBoxDrag){
    const x1=Math.min(assistBoxDrag.start[0],assistBoxDrag.current[0]),y1=Math.min(assistBoxDrag.start[1],assistBoxDrag.current[1])
    const x2=Math.max(assistBoxDrag.start[0],assistBoxDrag.current[0]),y2=Math.max(assistBoxDrag.start[1],assistBoxDrag.current[1])
    assistBoxDrag=null
    if(x2-x1>=2&&y2-y1>=2)emit('assistBox',[x1,y1,x2,y2])
    paint();return
  }
  if(drag && drawing){
    const [x,y]=drag.handle===-2?point(event):rawPoint(event)
    if(x!==drag.start[0]||y!==drag.start[1])move(event)
  }
  if(drawing?.bbox && drag && (drag.handle!==-2 || (drawing.bbox[2]>=1 && drawing.bbox[3]>=1))){
    const draft=clone(drag.original)
    const index=draft.objects.findIndex(object=>object.id===drawing!.id)
    if(index<0 || JSON.stringify(draft.objects[index])!==JSON.stringify(drawing)){
      if(index<0)draft.objects.push(drawing)
      else draft.objects[index]=drawing
      draft.disposition='normal'
      draft.reason=''
      emit('change',draft)
    }
    if(drag.handle>=5)emit('placed',drag.handle-5)
  }
  editing.value=false;drawing=null;drag=null;paint()
}
function cancel(){editing.value=false;drawing=null;drag=null;assistBoxDrag=null;paint()}
function leave(){hoverPoint=null;if(props.showCrosshair)paint()}
defineExpose({editing,fit:viewport.fitImage,zoom100:viewport.showOriginalSize,zoomIn:viewport.zoomIn,zoomOut:viewport.zoomOut,sourceToViewport:viewport.sourceToViewport,pointerToSource:point,startPan:viewport.startPan,handleWheel:viewport.handleWheel})
</script>
<template><div ref="host" class="annotation-canvas" @wheel.prevent="viewport.handleWheel"><canvas ref="canvas" tabindex="0" :aria-label="sample.file_name" @contextmenu.prevent @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="cancel" @pointerleave="leave" @keydown.esc="cancel"/><p v-if="error" class="annotation-error" role="alert">{{error}}</p></div></template>
<style scoped>.annotation-canvas{position:relative;width:100%;height:100%;min-height:240px;overflow:hidden;background:var(--am-page)}canvas{width:100%;height:100%;display:block;touch-action:none}.annotation-error{position:absolute;inset:12px auto auto 12px}</style>
