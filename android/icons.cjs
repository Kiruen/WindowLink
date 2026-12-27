const fs=require('fs'),lucide=require('lucide');
function path([type,a]) {
 const x=+a.x,y=+a.y,w=+a.width,h=+a.height;
 switch(type) {
  case 'line':return 'M'+a.x1+' '+a.y1+' L'+a.x2+' '+a.y2;
  case 'path':return a.d;
  case 'polyline':case 'polygon':return 'M'+a.points+(type==='polygon'?' Z':'');
  case 'circle':return 'M'+(a.cx-a.r)+' '+a.cy+'a'+a.r+' '+a.r+' 0 1 0 '+(2*a.r)+' 0a'+a.r+' '+a.r+' 0 1 0 '+(-2*a.r)+' 0';
  case 'rect':return 'M'+x+' '+y+'h'+w+'v'+h+'h-'+w+'Z';
  default:throw Error(type);
 }
}
const icons={mark:'PanelsTopLeft',windows:'LayoutGrid',star:'Star',switcher:'ArrowLeftRight',type:'Keyboard',touch:'Pointer',drag:'Move',pan:'Hand',pad:'Mouse',pip:'PictureInPicture2',reset:'Scan',menu:'Ellipsis',back:'ArrowLeft',search:'Search',close:'X',refresh:'RefreshCw',link:'Link',screen:'Monitor',send:'Send',expand:'Maximize',rotate:'RotateCw',lock:'Lock',heart:'History'};
Object.assign(icons,{settings:'Settings2',paste:'ClipboardPaste',connect_device:'ArrowUpRight',list:'List',filter:'ListFilter',eye_off:'EyeOff',pencil:'SquarePen',fold:'PanelBottomClose'});
Object.assign(icons,{up:'ChevronUp',down:'ChevronDown',left:'ChevronLeft',right:'ChevronRight'});
for(const [name,key] of Object.entries(icons)){
 const mark=name==='mark';
 const body=lucide[key][2].map(t=>'<path android:pathData="'+path(t)+'" android:strokeLineCap="round" android:strokeLineJoin="round" android:strokeWidth="1.9" android:strokeColor="#ffffffff"/>').join('');
 const content=mark?'<path android:fillColor="#106e60" android:pathData="M0,0H24V24H0Z"/><group android:translateX="5" android:translateY="5" android:scaleX="0.58" android:scaleY="0.58">'+body+'</group>':body;
 fs.writeFileSync(process.argv[2]+'/'+name+'.xml','<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="24dp" android:height="24dp" android:viewportWidth="24" android:viewportHeight="24">'+content+'</vector>');
}
