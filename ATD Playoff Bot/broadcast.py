"""Top-down video of a saved game: dots, ball, live score, lineups, play-by-play."""
import math
import os
from pathlib import Path
import random
import subprocess
import tempfile
import threading

from PIL import Image, ImageDraw

import render
import replay

W,H,FPS=960,540,12
# Full court, 94 x 50 feet, drawn horizontally.
SCALE=5.9
LEFT,TOP=(W-94*SCALE)/2,118
TEAM=('#46dfb0','#ff9d57')
INK='#0b111c'
WOOD,LINE='#1b2b41','#4d6585'
COLUMN=190
CACHE=Path(tempfile.gettempdir())/'atd-sim-broadcasts'
KEEP=12
_lock=threading.Lock()


def spot(x,y):
    return LEFT+x*SCALE,TOP+y*SCALE


def ease(t):
    t=max(0,min(1,t))
    return t*t*(3-2*t)


def mix(a,b,t):
    return a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t


def attack(side,quarter):
    """True when this team shoots at the right-hand basket; sides swap at half."""
    return (side==0)==(quarter<2 or quarter>3)


def place(depth,y,right):
    """Feet from the attacked baseline to court coordinates."""
    return (94-depth if right else depth),(y if right else 50-y)


def initials(name):
    parts=[p for p in name.replace('-',' ').split() if p.casefold().strip('.') not in ('jr','sr','ii','iii','iv')]
    return (parts[0][0]+parts[-1][0]).upper() if len(parts)>1 else name[:2].upper()


def base(series,game,logos):
    image=Image.new('RGB',(W,H),render.BG);d=ImageDraw.Draw(image)
    d.rectangle((0,0,W,4),fill=render.ACCENT)
    d.rectangle((*spot(0,0),*spot(94,50)),fill=WOOD,outline=LINE,width=2)
    d.line((*spot(47,0),*spot(47,50)),fill=LINE,width=2)
    d.ellipse((*spot(41,19),*spot(53,31)),outline=LINE,width=2)
    for right in (False,True):
        def box(a,b):
            (x1,y1),(x2,y2)=spot(*place(*a,right)),spot(*place(*b,right))
            return min(x1,x2),min(y1,y2),max(x1,x2),max(y1,y2)
        d.rectangle(box((0,17),(19,33)),outline=LINE,width=2)
        d.ellipse(box((13,19),(25,31)),outline=LINE,width=2)
        arc=[(0,3),(14,3)]+[(5.25+23.75*math.cos(a/20),25+23.75*math.sin(a/20)) for a in range(-23,24)]+[(14,47),(0,47)]
        d.line([spot(*place(*p,right)) for p in arc],fill=LINE,width=2,joint='curve')
        d.line((*spot(*place(4,22,right)),*spot(*place(4,28,right))),fill=render.TEXT,width=3)
        d.ellipse(box((4.5,24.25),(6,25.75)),outline='#ff9d57',width=2)
    teams=(series['high'],series['low'])
    for s,team in enumerate(teams):
        render.logo(image,logos[s],((W//2-188,14) if s==0 else (W//2+132,14)),56)
        size=render.fit(d,team['name'],250,24)
        d.text((W//2-202 if s==0 else W//2+202,42),team['name'],font=render.font(size,True),fill=render.TEXT,anchor='rm' if s==0 else 'lm')
        d.ellipse((*((14,36) if s==0 else (W-26,36)),*((26,48) if s==0 else (W-14,48))),fill=TEAM[s])
        x=12 if s==0 else W-12
        d.text((x,TOP-4),'ON COURT',font=render.font(13,True),fill=render.MUTED,anchor='ls' if s==0 else 'rs')
        d.text((COLUMN-8 if s==0 else W-COLUMN+8,TOP-4),'PTS',font=render.font(13,True),fill=render.MUTED,anchor='rs' if s==0 else 'ls')
    label=('TEST  |  ' if series.get('is_test') else '')+f"SERIES {series['id']}  |  GAME {game['number']}"
    d.text((W//2,H-10),label+'  |  Simulated. Play order is illustrated from the saved box score.',font=render.font(13),fill=render.MUTED,anchor='ms')
    return image


class Sprites:
    """Small images drawn once and pasted each frame, which keeps CPU low."""
    def __init__(self,boxes):
        self.dots={}
        for s,box in enumerate(boxes):
            for i,r in enumerate(box):
                for hot in (False,True):
                    self.dots[s,i,hot]=self.dot(TEAM[s],initials(r['name']),hot)
        big=Image.new('RGBA',(44,44));d=ImageDraw.Draw(big)
        d.ellipse((2,2,42,42),fill='#ffd166',outline=INK,width=5)
        self.balls=[big.resize((n,n),Image.LANCZOS) for n in range(11,18)]

    @staticmethod
    def dot(color,label,hot):
        big=Image.new('RGBA',(120,120));d=ImageDraw.Draw(big)
        if hot:d.ellipse((2,2,118,118),outline='#ffffff',width=8)
        d.ellipse((14,14,106,106),fill=color,outline=INK,width=5)
        d.text((60,60),label,font=render.font(38,True),fill=INK,anchor='mm')
        return big.resize((30,30),Image.LANCZOS)


def formation(rng,event,previous=None):
    """Where the ten players stand when the play resolves, in court feet."""
    side=event['side'];right=attack(side,event['quarter'])
    spots=[(30,25),(24,8),(24,42),(9,14),(9,36)]
    rng.shuffle(spots)
    order=list(event['on'][side])
    shooter=event['player'];at={}
    if event['kind']=='free':target=(19,25)
    elif event['kind']=='turnover':target=(rng.uniform(18,36),rng.uniform(10,40))
    elif event['value']==3:
        angle=rng.uniform(-1.45,1.45)
        target=(5.25+25.5*math.cos(angle),25+25.5*math.sin(angle))
        if not 3<target[1]<47:target=(rng.uniform(3,11),1.6 if target[1]<25 else 48.4)
    else:
        reach=rng.uniform(2.5,6) if rng.random()<.6 else rng.uniform(8,17)
        angle=rng.uniform(-1.3,1.3);target=(5.25+reach*math.cos(angle),25+reach*math.sin(angle))
    if event['kind']=='free':spots=[(12,15.5),(12,34.5),(30,18),(30,32),(8,15.5)]
    # Keep teammates clear of the shooter so the dots stay readable.
    spots.sort(key=lambda p:(p[0]-target[0])**2+(p[1]-target[1])**2,reverse=True)
    for p in order:
        at[side,p]=target if p==shooter else spots.pop(0)
    for mine,theirs in zip(order,event['on'][1-side]):
        x,y=at[side,mine]
        if event['kind']=='free' and mine==shooter:x,y=26,25
        else:
            gap=math.hypot(x-5.25,y-25) or 1;pull=min(.75,5.5/gap)
            x,y=x+(5.25-x)*pull,y+(25-y)*pull
        at[1-side,theirs]=(x,y+rng.uniform(-1,1))
    return {k:place(max(1.5,x+(0 if k==(side,shooter) else rng.uniform(-1,1))),max(1.5,min(48.5,y)),right) for k,(x,y) in at.items()}


def frames(series,game,logos=(None,None)):
    """Yield RGB frames. Callers must not modify them."""
    events=replay.build(game);boxes=game['boxes']
    scene=base(series,game,logos);sprites=Sprites(boxes)
    blank=scene.copy()  # untouched background for redrawing panels
    before=dict(score=[0,0],totals=[[0]*10,[0]*10])
    where={};ball=(47,25);log=[];shown=None

    def panel(d,area):
        scene.paste(blank.crop(area),area[:2])

    def scoreboard(score,quarter,left):
        area=(W//2-130,10,W//2+130,100);panel(None,area);d=ImageDraw.Draw(scene)
        for s in (0,1):
            d.text((W//2-64 if s==0 else W//2+64,40),str(score[s]),font=render.font(42,True),fill=TEAM[s],anchor='mm')
        d.text((W//2,40),'-',font=render.font(30,True),fill=render.MUTED,anchor='mm')
        name=f'Q{quarter+1}' if quarter<4 else 'OT'
        d.text((W//2,82),f'{name}  {int(left)//60}:{int(left)%60:02d}',font=render.font(20,True),fill=render.TEXT,anchor='mm')

    def rosters(event,totals):
        for s in (0,1):
            area=(0,TOP,COLUMN,TOP+290) if s==0 else (W-COLUMN,TOP,W,TOP+290)
            panel(None,area);d=ImageDraw.Draw(scene)
            for n,p in enumerate(sorted(event['on'][s])):
                y=TOP+26+n*50;hot=s==event['side'] and p==event['player']
                name=replay.short(boxes[s][p]['name'])
                icon=sprites.dots[s,p,False]
                scene.paste(icon,(8 if s==0 else W-38,y-15),icon)
                d.text((44 if s==0 else W-44,y),name,font=render.font(render.fit(d,name,104,17),True),
                       fill=render.TEXT if hot else '#c6d2e4',anchor='lm' if s==0 else 'rm')
                d.text((COLUMN-8 if s==0 else W-COLUMN+8,y),str(totals[s][p]),font=render.font(19,True),fill=TEAM[s],anchor='rm' if s==0 else 'lm')

    def ticker():
        area=(0,int(TOP+50*SCALE+6),W,H-28);panel(None,area);d=ImageDraw.Draw(scene)
        for n,(line,color,bold) in enumerate(log[-3:][::-1]):
            size=(22,16,16)[n]
            d.text((W//2,area[1]+16+(0,27,47)[n]),line,font=render.font(render.fit(d,line,W-40,size),n==0 and bold),
                   fill=color if n==0 else render.MUTED,anchor='mm')

    def draw(positions,ball_at,lift=0,hot=None):
        frame=scene.copy()
        for key in sorted(positions,key=lambda k:k==hot):
            x,y=spot(*positions[key]);icon=sprites.dots[key[0],key[1],key==hot]
            frame.paste(icon,(int(x)-15,int(y)-15),icon)
        x,y=spot(*ball_at)
        if not lift:x,y=x+11,y+10  # beside the carrier, not over the initials
        icon=sprites.balls[min(6,int(lift*6.99))]
        frame.paste(icon,(int(x-icon.width/2),int(y-icon.height/2-lift*16)),icon)
        return frame

    def title(heading,sub,seconds):
        frame=scene.copy();d=ImageDraw.Draw(frame)
        d.rounded_rectangle((W//2-230,205,W//2+230,325),radius=16,fill=INK,outline=render.ACCENT,width=3)
        d.text((W//2,247),heading,font=render.font(34,True),fill=render.TEXT,anchor='mm')
        d.text((W//2,292),sub,font=render.font(render.fit(d,sub,430,20),True),fill=render.MUTED,anchor='mm')
        for _ in range(round(seconds*FPS)):yield frame

    scoreboard([0,0],0,720);rosters(dict(events[0],player=None),before['totals'])
    yield from title(f"GAME {game['number']}",f"{series['high']['name']} vs {series['low']['name']}",2)
    for index,event in enumerate(events):
        rng=random.Random(event['motion']);side=event['side'];key=(side,event['player'])
        if index and events[index-1]['quarter']!=event['quarter']:
            q=event['quarter']
            yield from title('HALFTIME' if q==2 else 'OVERTIME' if q==4 else f'END OF Q{q}',
                             f"{before['score'][0]} - {before['score'][1]}",1.5)
            ball=(47,25)
        again=index and events[index-1]['side']==side and events[index-1]['quarter']==event['quarter']
        target=formation(rng,event);start={}
        for k,goal in target.items():
            start[k]=where.get(k,(47,52))  # substitutes walk on at the scorer's table
        on=event['on']
        if on!=shown:
            rosters(event,before['totals']);shown=on
        right=attack(side,event['quarter']);hoop=place(5.25,25,right)
        passer=event.get('assist')
        if passer is None:passer=rng.choice([p for p in on[side] if p!=event['player']])
        giver=(side,passer)
        big=event['points']>0
        count=6 if again else 8
        for f in range(count):
            t=(f+1)/count;moved=ease(t/.62)
            now={k:mix(start[k],target[k],moved) for k in target}
            if t<.35:at=mix(ball,now[giver],ease(t/.35));lift=0
            elif t<.62:at=mix(now[giver],now[key],ease((t-.35)/.27));lift=.2
            elif event['kind']=='turnover':
                taker=(1-side,event['steal'] if event['steal'] is not None else on[1-side][0])
                at=mix(now[key],now[taker],ease((t-.62)/.38));lift=0
            else:
                goal=hoop
                if event.get('block') is not None:goal=mix(now[key],hoop,.4)
                u=(t-.62)/.38;at=mix(now[key],goal,u);lift=math.sin(math.pi*min(1,u*.9))
            if f==0:scoreboard(before['score'],event['quarter'],event['left'])
            yield draw(now,at,lift,key)
        where={**where,**target}
        line=replay.describe(event,boxes)
        log.append((line,TEAM[side] if big else render.TEXT,big));ticker()
        if big:
            scoreboard(event['score'],event['quarter'],event['left']);rosters(event,event['totals'])
        if event['kind']=='turnover':ball=target[taker]
        elif big:ball=hoop
        elif event.get('rebound') is not None:ball=target[side if event['kept'] else 1-side,event['rebound']]
        else:ball=mix(hoop,(47,25),.15)
        still=draw(target,ball if not big else hoop,.01 if big else 0,key)
        for _ in range(3 if big else 1):yield still
        before=event
    scoreboard(game['scores'],len(game['quarters'][0])-1,0)
    winner=(series['high'],series['low'])[game['winner']]
    yield from title('FINAL'+(' / OT' if game['ot'] else ''),f"{winner['name']} win {max(game['scores'])}-{min(game['scores'])}",4)


def encode(images,path,crf=27):
    """Stream frames to H.264. Returns the length in seconds."""
    import imageio_ffmpeg
    command=[imageio_ffmpeg.get_ffmpeg_exe(),'-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}',
             '-r',str(FPS),'-i','-','-an','-c:v','libx264','-preset','veryfast','-tune','animation','-crf',str(crf),
             '-pix_fmt','yuv420p','-threads','1','-movflags','+faststart',str(path)]
    count=0
    with tempfile.TemporaryFile() as errors:
        process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=errors)
        try:
            for image in images:
                process.stdin.write(image.tobytes());count+=1
            process.stdin.close()
            code=process.wait(timeout=120)
        except BrokenPipeError:
            code=process.wait(timeout=30)or 1
        finally:
            if process.poll() is None:process.kill();process.wait()
        if code:
            errors.seek(0)
            raise RuntimeError('Video encoding failed: '+errors.read()[-500:].decode(errors='replace'))
    return count/FPS


def video(series,game,logos=(None,None)):
    """Path and seconds for this game's MP4. One render at a time; recent ones kept."""
    import hashlib
    key=hashlib.sha256(f"{series.get('guild')}:{series['id']}:{game['number']}:{game['seed']}".encode()).hexdigest()[:24]
    with _lock:
        CACHE.mkdir(parents=True,exist_ok=True)
        done=next(iter(CACHE.glob(key+'-*.mp4')),None)
        if done:
            os.utime(done)
            return done,float(done.stem.split('-')[1])
        partial=CACHE/(key+'.part.mp4')
        try:
            seconds=encode(frames(series,game,logos),partial)
            done=CACHE/f'{key}-{seconds:.1f}.mp4'
            os.replace(partial,done)
        finally:
            partial.unlink(missing_ok=True)
        for old in sorted(CACHE.glob('*-*.mp4'),key=lambda p:p.stat().st_mtime,reverse=True)[KEEP:]:
            old.unlink(missing_ok=True)
        return done,seconds
