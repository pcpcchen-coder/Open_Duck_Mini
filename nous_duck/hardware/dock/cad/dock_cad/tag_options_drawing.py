"""矮標籤方案的比較圖與頭部姿勢示意圖（`docs/validation/dock-low-tag-options-2026-12-25.md` 用）。

    python -m dock_cad.tag_options_drawing ../images

開發工具：需要 matplotlib 與 macOS 內建的 Heiti TC，CI 不跑。乙、丙沒有 CAD，外形是示意。
"""
import sys,numpy as np,matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle as R, Polygon as Pg, Circle
from .tag import tag_bits
plt.rcParams["font.family"]=["Heiti TC"]; plt.rcParams["axes.unicode_minus"]=False
BL,RD,YE,OR="#5f87a0","#9c3f3c","#d8a24a","#f0b95a"
def tag(a,i,y,z,s):
    p=s*10/8; a.add_patch(R((y-p/2,z-p/2),p,p,fc="w",ec="#999",lw=.6,zorder=6)); a.add_patch(R((y-s/2,z-s/2),s,s,fc="k",zorder=7))
    b=np.array(tag_bits(i)); n=b.shape[0]
    if n==6: b=np.pad(b,1); n=8
    if n==10: b=b[1:9,1:9]; n=8
    c=s/n
    for r in range(n):
        for q in range(n):
            if b[r,q]: a.add_patch(R((y-s/2+q*c,z+s/2-(r+1)*c),c,c,fc="w",ec="w",lw=.2,zorder=8))
def dim(a,p,q,t,off=(0,0),rot=0):
    a.annotate("",p,q,arrowprops=dict(arrowstyle="<->",color="#222",lw=1.1)); a.text((p[0]+q[0])/2+off[0],(p[1]+q[1])/2+off[1],t,ha="center",va="center",fontsize=12,rotation=rot,bbox=dict(fc="w",ec="none",pad=1),zorder=20)
def dock(a,side):
    if side:
        for r,c in ((( -62,0,50,260),BL),((-42,260,30,160),BL),((-42,420,30,90),RD),((-12,153,54,100),YE),((-62,0,198,125),"#86a9bd")): a.add_patch(R(r[:2],r[2],r[3],fc=c,ec="#333",lw=.7))
    else:
        a.add_patch(R((-184,0),84,125,fc="#86a9bd",ec="#333",lw=.7)); a.add_patch(R((100,0),84,125,fc="#86a9bd",ec="#333",lw=.7))
        a.add_patch(R((-100,0),200,420,fc=BL,ec="#333",lw=.7)); a.add_patch(Pg([(-100,420),(-100,442),(0,510),(100,442),(100,420)],fc=RD,ec="#333",lw=.7)); a.add_patch(Circle((0,468),17,fc="#ffe27a",ec="#333")); a.add_patch(R((-78,153),156,100,fc=YE,ec="#333",lw=.7))
def fig(name,title,tags,plates,h,w,notes,old=False):
    top=960 if old else 620
    f,(a,b)=plt.subplots(1,2,figsize=(12,9 if old else 7.2),gridspec_kw=dict(width_ratios=[1.45,1]))
    dock(a,0); dock(b,1)
    for y0,y1,z0,z1 in plates:
        a.add_patch(R((y0,z0),y1-y0,z1-z0,fc=OR,ec="#333",lw=.8,zorder=4))
    for z0,z1 in {(p[2],p[3]) for p in plates}: b.add_patch(R((-12,z0),6,z1-z0,fc=OR,ec="#333",lw=.8,zorder=5))
    if plates and not old: b.add_patch(R((-46,288),34,108,fc=OR,ec="#333",lw=.8,zorder=4,alpha=.85))
    if old: b.add_patch(R((-187,0),125,240,fc=OR,ec="#333",lw=.8,alpha=.8)); b.add_patch(R((-34,125),20,670,fc=OR,ec="#333",lw=.8,zorder=4))
    for i,y,z,s in tags: tag(a,i,y,z,s)
    zt=tags[0][2]; b.plot([-12,120],[zt,zt],color="#666",ls=":",lw=1)
    b.text(125,zt,f"標籤中心\n離地 {zt} mm",va="center",fontsize=11)
    L=-max(w/2,184)-45; dim(a,(L,0),(L,h),f"總高 {h}",rot=90); dim(a,(-w/2,-35),(w/2,-35),f"總寬 {w}")
    dim(b,(-187 if old else -62,-35),(136,-35),f"深 {323 if old else 198}")
    for ax,t in ((a,"正面（面對充電座）"),(b,"側面（右邊是房間）")):
        ax.axhline(0,color="#444",lw=1.2); ax.set_aspect("equal"); ax.set_ylim(-70,top); ax.axis("off"); ax.set_title(t,fontsize=13)
    a.set_xlim(L-40,max(w/2,184)+30); b.set_xlim(-215 if old else -110,290)
    f.suptitle(title,fontsize=17,y=.98); f.text(.5,.02,notes+"\n示意圖，單位 mm，照充電座設計檔的尺寸。只有合成畫面與模擬，沒有列印、沒有實機驗證。",ha="center",fontsize=11.5,linespacing=1.6)
    f.tight_layout(rect=(0,.09,1,.96)); f.savefig(f"{sys.argv[1]}/{name}.png",dpi=110); plt.close(f)
fig("option-A-paper","方案甲：只換貼紙（不印任何東西）",[(100,-50,340,75),(101,50,340,75)],[],510,368,"上椅背原本那張換成兩張小的：黑框 75 mm，中心相距 100 mm。")
fig("option-B-wings","方案乙：椅背兩側加小翼",[(100,-125,340,100),(0,0,340,100),(101,125,340,100)],[(-188,-63,277,403),(63,188,277,403)],510,376,"保留椅背原有那張，左右各加一片，共三張：黑框 100 mm，中心相距 125 mm。橘色是要新印的，約 150 g。")
fig("option-C-panel","方案丙：上椅背正面蓋一片板",[(100,-87.5,355,140),(101,87.5,355,140)],[(-175,175,267,443)],510,368,"蓋住椅背原有那張，貼兩張大的：黑框 140 mm，中心相距 175 mm。橘色是要新印的，約 260 g。")
fig("previous-tall-board","對照：原本的立板（使用者說太大）",[(100,-150,800,150),(101,150,800,150)],[(-248,248,701,900),(-130,-110,125,701),(110,130,125,701)],900,496,"黑框 150 mm，中心相距 300 mm。橘色是要新印的，約 830 g。",old=True)

# 頭部姿勢
f,ax=plt.subplots(1,3,figsize=(13,4.6))
for a,(t,n,p,s) in zip(ax,(("開車時（現在就這樣）",0,-38,"頭 −38°：低頭看路"),("座前停下看標籤（矮的方案）",0,-10,"頭 −10°：接近平視，略低"),("座前停下看標籤（原立板）",5,17,"脖子 5°、頭 17°：仰頭"))):
    a.add_patch(R((-60,132),120,130,fc="#e8e4da",ec="#333")); a.add_patch(R((-75,0),150,90,fc="#777",ec="#333")); a.add_patch(R((-15,90),30,45,fc="#aaa",ec="#333"))
    r=np.radians(n); q=np.array([20-66*np.sin(r)*1,262+66*np.cos(r)]); a.plot([20,q[0]],[262,q[1]],color="#555",lw=9,solid_capstyle="round")
    c,sn=np.cos(np.radians(p)),np.sin(np.radians(p)); T=lambda v:np.array(v)@np.array([[c,sn],[-sn,c]])+q
    a.add_patch(Pg(T([(-45,0),(80,0),(80,70),(-45,80)]),fc="#e8e4da",ec="#333")); a.add_patch(Pg(T([(80,8),(125,5),(125,18),(80,30)]),fc="#f0a030",ec="#333")); a.add_patch(Circle(T((55,48)),10,fc="k"))
    e=T((80,40)); d=T((230,40)); a.annotate("",d,e,arrowprops=dict(arrowstyle="->",color="#1c6fb5",lw=2)); a.plot([e[0],e[0]+160],[e[1]]*2,color="#999",ls=":")
    a.set_title(t,fontsize=14); a.text(75,-45,s,ha="center",fontsize=12); a.set_xlim(-110,300); a.set_ylim(-70,520); a.set_aspect("equal"); a.axis("off"); a.axhline(0,color="#444")
f.text(.5,.02,"頭的角度示意，外形不照比例。藍箭頭是頭朝的方向，灰虛線是水平。角度是名目值，沒有實機量過。",ha="center",fontsize=11)
f.tight_layout(rect=(0,.06,1,1)); f.savefig(sys.argv[1]+"/head-pose.png",dpi=110)
