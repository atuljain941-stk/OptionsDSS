"""Hand-shaped, synthetic histories for ten distinct setup families."""
import numpy as np
import pandas as pd


def frame(closes,end='2026-12-30 10:00'):
    c=np.asarray(closes,dtype=float)
    return pd.DataFrame(dict(Open=c-.1,High=c+.5,Low=c-.5,Close=c),index=pd.date_range(end=end,periods=len(c),freq='5min',tz='America/New_York'))

def path(points,n):
    x,y=zip(*points);return frame(np.interp(np.arange(n),x,y))

def signal(f,row):
    f=f.copy();f.iloc[-1]=row;return f

def fixtures():
    out={}
    out[1]=signal(path([(0,125),(25,120),(30,110),(35,118),(42,108),(49,112),(55,100),(65,111),(79,100.5),(80,101)],81),(100,102,99.8,101.8))
    f=frame(list(80+np.arange(80)*.5)+[119,119.5,119.2,119.4,119.1,119.4,119.3,120.8,118.7]);f.iloc[-9:-2,0]=f.Close.iloc[-9:-2]+.15
    f.iloc[-2]=[119.4,121,119.2,120.8];out[2]=signal(f,(120.5,120.9,118.6,118.7))
    out[3]=signal(frame(100+2*np.sin(np.arange(81)*2*np.pi/12)),(101.6,103.5,101.5,103.4))
    out[4]=signal(frame(list(80+np.arange(80)*.4)+[110,109,108,110,109,107,106,106.5,106,108.6]),(106,108.8,105.7,108.6))
    out[5]=signal(path([(0,90),(35,100),(49,108),(56,106),(65,110),(72,108),(79,111),(80,109)],81),(111.1,111.5,108,108.1))
    out[6]=signal(path([(0,90),(40,100),(50,107),(55,103),(60,109),(65,105),(70,111),(75,107),(79,109),(80,110)],81),(108.2,110,107.9,109.9))
    out[7]=signal(path([(0,120),(35,115),(45,120),(58,100),(70,111),(72,109),(73,107)],74),(109.8,110,106.5,106.7))
    f=frame(100+3*np.sin(np.arange(81)*2*np.pi/10));f['High']=f.Close+1.5;f['Low']=f.Close-1.5
    out[8]=signal(f,(94.3,98.1,94.0,97.9))
    out[9]=signal(frame(100+np.sin(np.arange(81)*2*np.pi/12)),(104,105,100,100.2))
    out[10]=signal(path([(0,100),(30,105),(40,102),(50,110),(60,100),(72,115),(79,111),(80,112)],81),(110.7,112.2,110.4,112.1))
    return out
