"""Qt vector mockups for the shared Windows/Linux widget and settings design."""
import math
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QGuiApplication, QPainter, QImage, QFont, QColor, QPen, QPainterPath

app = QGuiApplication([])
out = Path(sys.argv[1])
out.mkdir(exist_ok=True, parents=True)
ink, muted, cyan, lilac, green = "#f0f5ff","#a1afc8","#7ee6fb","#bca7ff","#89eacb"
bg, surface, line = "#060b14","#0b1321","#243147"
cos,sin,tau = math.cos, math.sin, math.tau

def start(w,h):
    global image,g
    scale = int(os.environ.get("RENDER_SCALE","2"))
    image = QImage(w*scale,h*scale,QImage.Format_ARGB32)
    image.fill(QColor(bg))
    g = QPainter(image)
    g.scale(scale,scale)
    g.setRenderHint(QPainter.Antialiasing)
    g.setRenderHint(QPainter.TextAntialiasing)

def save(name):
    g.end()
    image.save(str(out/(name+'.png')))

def pen(color,width=1):
    p = QPen(QColor(color),width)
    p.setCapStyle(Qt.RoundCap)
    g.setPen(p)
    g.setBrush(Qt.NoBrush)

def text(x,y,s,size=15,color=ink,align='left',bold=False,family='Noto Sans',spacing=0):
    f=QFont(family)
    f.setPixelSize(size)
    f.setWeight(QFont.DemiBold if bold else QFont.Normal)
    f.setLetterSpacing(QFont.AbsoluteSpacing,spacing)
    g.setFont(f)
    g.setPen(QColor(color))
    w=g.fontMetrics().horizontalAdvance(s)
    x-=w/2 if align=='center' else w if align=='right' else 0
    g.drawText(QPointF(x,y+(g.fontMetrics().ascent()-g.fontMetrics().descent())/2),s)

def icon(x,y,s,size=21,color=muted):
    text(x,y,s,size,color,'center',False,'Material Symbols Rounded')

def rule(x,y,X,Y,c=line,w=1):
    pen(c,w)
    g.drawLine(QPointF(x,y),QPointF(X,Y))

def block(x,y,w,h,r,c,edge=None):
    if edge: pen(edge)
    else: g.setPen(Qt.NoPen)
    g.setBrush(QColor(c))
    g.drawRoundedRect(QRectF(x,y,w,h),r,r)

def dot(x,y,r,c):
    block(x-r,y-r,r*2,r*2,r,c)

def arc(x,y,r,f,c,w=1,offset=0):
    pen(c,w)
    g.drawArc(QRectF(x-r,y-r,2*r,2*r),int((90-offset*360)*16),-int(360*16*f))

def toggle(x,y,on):
    block(x-21,y-11,42,22,11,cyan if on else "#31405b")
    dot(x+(10 if on else -10),y,8,bg if on else ink)

def cap(x,y,s,c=cyan,align='left'):
    text(x,y,s,11,c,align,True,spacing=1.9)

def wave(x,y,w,h,color=cyan):
    for j in range(3):
        path=QPainterPath()
        for i in range(101):
            t=i/100
            a=x+w*(t-.5)
            b=y+h*sin(math.pi*t)**1.7*(.67*sin(17*t+j*.97)+.32*cos(t*33+j))
            if i: path.lineTo(a,b)
            else: path.moveTo(a,b)
        pen([color,lilac,"#6083cf"][j],1.35)
        g.drawPath(path)

def orb(x,y,r,kind):
    g.save()
    g.translate(x,y)
    g.scale(r/100,r/100)
    if kind=='voice':
        for j in range(3):
            path=QPainterPath()
            for i in range(121):
                a=i*tau/120
                R=72+16*sin(3*a+j*tau/3)+7*cos(5*a)
                X,Y=R*cos(a),R*sin(a)*.82
                if not i: path.moveTo(X,Y)
                else: path.lineTo(X,Y)
                if i%3==0: dot(X,Y,1.65,[lilac,cyan,ink][j])
            pen([lilac,cyan,"#8591e0"][j],1.1)
            g.drawPath(path)
        arc(0,0,96,.28,cyan,1,.64)
        arc(0,0,96,.32,lilac,1,.12)
    else:
        for j in range(2):
            arc(0,0,91-j*10,1,["#395776","#385066"][j])
            for i in range(36):
                a=i*tau/36+j*.05
                dot((91-j*10)*cos(a),(91-j*10)*sin(a),1.7,cyan if j==0 else lilac)
        for i in range(25):
            h=(.5+.5*cos((i-12)/4))*(13+13*sin(i*2.3)+16*sin(i*.78)**2)+2
            rule((i-12)*5.4,-h,(i-12)*5.4,h,cyan if i<14 else lilac,2.4)
    g.restore()

widgets=[
('Clock','09:41','Sun, 20 Dec',.68,'schedule'),
('Clock & gauges','09:41','CPU  34%    RAM  61%',.41,'speed'),
('System','34%','Processor',.34,'memory'),
('System monitor','61%','Memory',.61,'monitor_heart'),
('Focus timer','18:15','Deep work',.73,'timer'),
('Now playing','Afterglow','Nova',.39,'music_note'),
('Weather','23°','Partly cloudy',.64,'partly_cloudy_day'),
('Countdown','12 days','Until launch',.8,'event'),
('Exchange rate','₹84.20','1 USD',.72,'currency_exchange'),
('Notes','03','Edit notes',.3,'edit_note'),
('Agenda','14:30','Client review',.6,'calendar_month'),
('Timers','04:12','Editing break',.42,'alarm')]
def dial(x,y,r,i):
    name,val,sub,p,sym=widgets[i]
    g.save()
    g.translate(x,y)
    g.scale(r/100,r/100)
    color=[cyan,lilac,green,cyan][i%4]
    dot(0,0,96,"#091322")
    arc(0,0,96,1,line)
    for j in range(96):
        a=tau*(j/96-.25)
        d=9 if j%8==0 else 4
        if i==5: d=7+5*sin(5*a)**2+3*cos(17*a)
        rule(81*cos(a),81*sin(a),(81+d)*cos(a),(81+d)*sin(a),color if j/96<p else "#3a4963",1.6 if j%4 else 2.1)
    arc(0,0,76,1,line,2)
    arc(0,0,76,p,color,2.2)
    dot(76*sin(p*tau),-76*cos(p*tau),3.2,ink)
    if i in (1,3):
        for k,f in enumerate([.61,.27]):
            arc(0,0,69-k*6,f,[lilac,green][k],2)
    if i==5:
        wave(0,-36,88,14)
        text(0,-8,val,19,ink,'center',True)
        text(0,12,sub,12,muted,'center')
        dot(0,40,15,cyan)
        for j,ic in enumerate(['skip_previous','pause','skip_next']):icon((j-1)*33,40,ic,18,ink if j!=1 else bg)
    else:
        icon(0,-37,sym,23,color)
        text(0,0,val,32 if len(val)<6 else 23,ink,'center',True)
        text(0,28,sub,11 if i==1 else 13,muted,'center')
        if i==4:
            icon(0,51,'pause',18,cyan)
        if i==8:
            for j in range(14):
                a=(j-7)*4
                rule(a,46-j*.6+sin(j*2)*2,a+4,46-(j+1)*.6+sin((j+1)*2)*2,green,1.4)
    g.restore()

def logo(x,y):
    icon(x,y,'blur_on',29,cyan)
    text(x+24,y,'NIMBUS',15,ink,bold=True,spacing=2.3)

start(1320,1060)
logo(66,47)
text(62,101,"Desktop widgets",33,ink,bold=True)
cap(1254,100,"ORBIT   /   12 WIDGETS",muted,"right")
rule(62,142,1258,142)
for i,(name,*_) in enumerate(widgets):
    x=193+i%4*311
    y=276+i//4*291
    dial(x,y,110,i)
    text(x,y+133,name,17,ink,'center',True)
save('Widgets')

def bar(x,y):
    block(x,y,770,92,46,surface,'#304560')
    orb(x+51,y+46,35,'listen')
    text(x+103,y+36,'Ask Nimbus anything…',20,'#c3d1e7')
    icon(x+111,y+64,'auto_awesome',15,lilac)
    text(x+128,y+64,'Sonnet 5.5',13,muted)
    icon(x+216,y+64,'expand_more',15)
    for j,k in enumerate(['bolt','history','tune','remove']):
        icon(x+490+j*48,y+46,k,22,cyan if j==2 else muted)
    dot(x+722,y+46,28,cyan)
    icon(x+722,y+46,'mic',25,bg)

start(1160,810)
logo(58,50)
cap(1094,50,'QUICK SETTINGS',muted,'right')
block(195,120,770,456,28,surface,line)
for j,s in enumerate(['Settings','Models','Quick','Review','Widgets','Gallery','History','Tools']):
    text(230+sum([84,76,66,74,84,73,70,56][:j]),162,s,14,cyan if not j else muted,bold=not j)
icon(925,162,'close')
rule(228,190,932,190)
rule(230,190,291,190,cyan,2)
for j,(title,sub) in enumerate([('Microphone','Choose an input and test its level.'),('Quiet mode','Mute spoken replies while you work.'),('Review pause','Hold before sending or submitting.'),('Feedback','Choose how much detail you see.')]):
    y=232+j*74
    text(230,y-9,title,16,ink,bold=True)
    text(230,y+15,sub,13,muted)
    if j<3:
        toggle(905,y,j!=1)
        if j==0:wave(781,y,114,13)
        if j==2:text(841,y,'Customize',14,cyan,'right')
    else:
        for k,w in enumerate(['Quiet','Normal','Detailed']):
            text(720+k*83,y,w,14,cyan if k==1 else muted,'center')
        rule(778,y+19,828,y+19,cyan,2)
rule(228,489,932,489)
icon(239,532,'settings',19,cyan)
text(260,532,'All settings',15,cyan,bold=True)
icon(920,532,'arrow_forward',20,cyan)
bar(195,610)
save('Quick-settings')
start(1160,750)
logo(58,48)
cap(1094,48,'COMMAND BAR',muted,'right')
orb(580,257,153,'listen')
cap(580,447,'HEARING YOU',cyan,'center')
text(580,494,'“Set a focus timer for 25 minutes”',27,ink,'center')
bar(195,588)
save('Command-bar')

nav=['General','Models and keys','Voice','Audio','Hotkeys','Integrations','Learned','Widgets','Profiles','Appearance','Privacy','History','Usage','System']
icons=['tune','key','graphic_eq','mic','keyboard','extension','psychology','widgets','person','palette','shield','history','bar_chart','memory']
for page in ('Voice','Appearance','Widgets'):
    start(1220,850)
    block(0,0,252,850,0,surface)
    rule(252,0,252,850)
    logo(36,43)
    icon(37,100,'search',20)
    text(58,100,'Search settings',14,muted)
    rule(26,124,225,124)
    for i,n in enumerate(nav):
        y=160+i*48
        c=cyan if n==page else muted
        if n==page:rule(1,y-15,1,y+15,cyan,3)
        icon(38,y,icons[i],20,c)
        text(62,y,n,15,c,bold=n==page)
    icon(1175,44,'close',22)
    cap(310,53,'SETTINGS    /    '+page.upper())
    text(308,113,page,37,ink,bold=True)
    if page=='Widgets':
        text(310,169,'Choose which widgets appear on your desktop.',16,muted)
        text(1155,114,'+   New sticky note',16,cyan,'right')
        rule(308,208,1155,208)
        cap(310,253,'GALLERY',muted)
        text(1155,253,'Arrange widgets   ↗',15,cyan,'right')
        for k,i in enumerate([0,4,5,6,3,10]):
            x=438+294*(k%3)
            y=372+268*(k//3)
            dial(x,y,90,i)
            text(x-105,y+120,widgets[i][0],16,ink,bold=True)
            toggle(x+82,y+120,k in (0,1,2))
    else:
        voice=page=='Voice'
        if voice:orb(1005,208,128,'voice')
        else:dial(1005,208,118,4)
        text(310,173,'Choose how Nimbus sounds when it replies.' if voice else 'Set the size and position of your orb.',16,muted)
        block(310,230,185,43,22,'#14253a','#31465c')
        icon(336,252,'play_arrow' if voice else 'open_with',20,cyan)
        text(356,252,'Preview voice' if voice else 'Move orb',15,cyan,bold=True)
        cap(310,337,'SPEECH' if voice else 'ORB AND BAR')
        rows=[('Engine','Automatic uses the first available engine.','Automatic'),('Voice','Used for spoken replies.','Piper · English'),('Speed','Adjust the pace of spoken replies.','1×'),('Speak replies','Read Nimbus’s answers aloud.',True),('Reduce motion','Keep voice feedback still.',False)] if voice else [('Orb only','Open the command bar by clicking the orb.',True),('Always show the bar','Keep the input field visible.',False),('Orb size','Adjust the diameter on your desktop.','112 px'),('Position','Choose where Nimbus rests.','Bottom right'),('Reduce motion','Use still indicators and shorter transitions.',False)]
        for i,(title,desc,v) in enumerate(rows):
            y=407+89*i
            rule(310,y-45,1155,y-45)
            text(310,y-11,title,17,ink,bold=True)
            text(310,y+15,desc,14,muted)
            if isinstance(v,bool):toggle(1131,y,v)
            elif i==2:
                rule(860,y,1080,y,line,4)
                rule(860,y,957,y,cyan,4)
                dot(957,y,7,cyan)
                text(1155,y,v,15,ink,'right')
            else:
                text(1115,y,v,15,ink,'right')
                icon(1146,y,'expand_more',19,cyan)
    save('Settings-'+page)
