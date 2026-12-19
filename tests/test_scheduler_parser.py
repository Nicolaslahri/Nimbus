"""scheduler.parser: natural language -> Spec. Fixed clock (Wed 2026-12-16 14:30 Asia/Kolkata), no network.

Table driven: ONE_SHOT, RECURRING and EVENTS hold 250+ phrases (English, Hinglish, relative, absolute, recurring) with
the exact trigger, request, kind and open questions each must produce. Recurring phrases need python-dateutil (the
engine does too) and are skipped without it.
"""
import os
import socket
import sys
import types
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import dateutil  # noqa: F401
    HAVE_DU = True
except ImportError:
    HAVE_DU = False

from scheduler import model, parser as P  # noqa: E402
from scheduler.engine import compute_next, local_to_epoch  # noqa: E402
from scheduler.model import Kind, Trigger, ValidationError  # noqa: E402

TZ = "Asia/Kolkata"
NOW = datetime(2026, 12, 16, 14, 30, 0, tzinfo=ZoneInfo(TZ))  # a Wednesday
NY = "America/New_York"


def L(s, tz=TZ):
    """'2026-12-17 09:00[:SS]' local wall clock -> UTC epoch."""
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    return local_to_epoch(datetime.strptime(s, fmt), ZoneInfo(tz))


def local_str(ep, tz=TZ):
    d = datetime.fromtimestamp(ep, ZoneInfo(tz))
    return d.strftime("%Y-%m-%d %H:%M" + (":%S" if d.second else ""))


def ok(text, now=NOW, tz=TZ):
    r = P.parse(text, now=now, tz=tz)
    assert r is not None, f"not parsed: {text!r}"
    return r


ONE_SHOT = [
    ('start a timer for 2 hours then pause the music', 'at', '2026-12-16 16:30', 'pause the music', 'task', ()),
    ('in an hour and a half lock the screen', 'at', '2026-12-16 16:00', 'lock the screen', 'task', ()),
    ('in half an hour open slack', 'at', '2026-12-16 15:00', 'open slack', 'task', ()),
    ('in a couple of minutes mute the mic', 'at', '2026-12-16 14:32', 'mute the mic', 'task', ()),
    ('after 2 hours and 30 minutes shut down', 'at', '2026-12-16 17:00', 'shut down', 'task', ()),
    ('in 1.5 hours remind me to stretch', 'at', '2026-12-16 16:00', 'stretch', 'notify', ()),
    ('in 90 minutes turn off the lights', 'at', '2026-12-16 16:00', 'turn off the lights', 'task', ()),
    ('10 min from now play jazz', 'at', '2026-12-16 14:40', 'play jazz', 'task', ()),
    ('in 3 days at 5pm remind me about the invoice', 'at', '2026-12-19 17:00', 'the invoice', 'notify', ()),
    ('in 2 weeks send the report', 'at', '2026-12-30 14:30', 'send the report', 'task', ()),
    ('in 45 seconds take a screenshot', 'at', '2026-12-16 14:30:45', 'take a screenshot', 'task', ()),
    ('tomorrow at 9am open my edit layout', 'at', '2026-12-17 09:00', 'open my edit layout', 'task', ()),
    ('tomorrow morning remind me to call the bank', 'at', '2026-12-17 08:00', 'call the bank', 'notify', ()),
    ('tonight at 9 remind me to stretch', 'at', '2026-12-16 21:00', 'stretch', 'notify', ()),
    ('tonight lock the screen', 'at', '2026-12-16 21:00', 'lock the screen', 'task', ()),
    ('this evening open netflix', 'at', '2026-12-16 18:00', 'open netflix', 'task', ()),
    ('next Monday 10am start the backup', 'at', '2026-12-21 10:00', 'start the backup', 'task', ()),
    ('next Friday at 3pm remind me to book flights', 'at', '2026-12-25 15:00', 'book flights', 'notify', ('next_weekday',)),
    ('on Friday at 3pm send the weekly update', 'at', '2026-12-18 15:00', 'send the weekly update', 'task', ()),
    ('on 25 December at noon remind me to call grandma', 'at', '2026-12-25 12:00', 'call grandma', 'notify', ()),
    ('on December 25th at 8pm open the stream', 'at', '2026-12-25 20:00', 'open the stream', 'task', ()),
    ('at noon pause the music', 'at', '2026-12-17 12:00', 'pause the music', 'task', ()),
    ('at midnight lock the screen', 'at', '2026-12-17 00:00', 'lock the screen', 'task', ()),
    ('at 6:30pm open obs', 'at', '2026-12-16 18:30', 'open obs', 'task', ()),
    ('at 18:00 export the sequence', 'at', '2026-12-16 18:00', 'export the sequence', 'task', ()),
    ('at 7 wake me up', 'at', '2026-12-17 07:00', 'Wake up', 'notify', ()),
    ('wake me up at 6:30 am', 'at', '2026-12-17 06:30', 'Wake up', 'notify', ()),
    ('set an alarm for 7am', 'at', '2026-12-17 07:00', 'Alarm', 'notify', ()),
    ('remind me at 5 to pick up the kids', 'at', '2026-12-16 17:00', 'pick up the kids', 'notify', ()),
    ('remind me in 20 minutes to check the oven', 'at', '2026-12-16 14:50', 'check the oven', 'notify', ()),
    ('remind me tomorrow to send the invoice', 'at', '2026-12-17 09:00', 'send the invoice', 'notify', ()),
    ('at 9 open spotify', 'at', '2026-12-16 21:00', 'open spotify', 'task', ()),
    ('at 6 pause the music', 'at', '2026-12-16 18:00', 'pause the music', 'task', ()),
    ('at 10 turn off the lights', 'at', '2026-12-16 22:00', 'turn off the lights', 'task', ()),
    ('at 9 and 5pm open mail', 'at', '2026-12-16 21:00', 'open mail', 'task', ('several_times',)),
    ('remind me at 8 to call', 'at', '2026-12-16 20:00', 'call', 'notify', ()),
    ('at 8:30 pm remind me to stretch', 'at', '2026-12-16 20:30', 'stretch', 'notify', ()),
    ('tomorrow at 6 open obs', 'at', '2026-12-17 18:00', 'open obs', 'task', ()),
    ('tomorrow at 9 open obs', 'at', '2026-12-17 09:00', 'open obs', 'task', ()),
    ('tomorrow at 11 pm lock the screen', 'at', '2026-12-17 23:00', 'lock the screen', 'task', ()),
    ('remind me tomorrow', 'at', '2026-12-17 09:00', '', 'notify', ('what',)),
    ('open spotify at 3', 'at', '2026-12-16 15:00', 'open spotify', 'task', ()),
    ('on friday remind me to book', 'at', '2026-12-18 09:00', 'book', 'notify', ()),
    ('next Wednesday remind me to renew', 'at', '2026-12-23 09:00', 'renew', 'notify', ()),
    ('next week remind me to plan', 'at', '2026-12-21 09:00', 'plan', 'notify', ()),
    ('this weekend remind me to clean', 'at', '2026-12-19 09:00', 'clean', 'notify', ()),
    ('next month remind me to pay rent', 'at', '2027-01-01 09:00', 'pay rent', 'notify', ()),
    ('end of the month remind me to invoice', 'at', '2026-12-31 09:00', 'invoice', 'notify', ()),
    ('remind me on 3/4 to call', 'at', '2027-04-03 09:00', 'call', 'notify', ('date_order',)),
    ('remind me on 25/12 to call', 'at', '2026-12-25 09:00', 'call', 'notify', ()),
    ('remind me on 12/25 to call', 'at', '2026-12-25 09:00', 'call', 'notify', ()),
    ('remind me on 2026-12-31 at 11pm to celebrate', 'at', '2026-12-31 23:00', 'celebrate', 'notify', ()),
    ('remind me on 10 december to call', 'at', '2027-12-10 09:00', 'call', 'notify', ()),
    ('remind me on 29 february to', 'at', '2028-02-29 09:00', '', 'notify', ('what',)),
    ('remind me at sunset to close the shutters', 'at', '2026-12-16 17:27', 'close the shutters', 'notify', ()),
    ('in 10 minutes', 'at', '2026-12-16 14:40', '', 'task', ('what',)),
    ('in 5 minutes do that', 'at', '2026-12-16 14:35', 'do that', 'task', ('deictic',)),
    ('do this or that after 1 hour', 'at', '2026-12-16 15:30', 'do this or that', 'task', ('deictic',)),
    ('remind me in 5 minutes', 'at', '2026-12-16 14:35', '', 'notify', ('what',)),
    ('in 5 minutes open the calendar', 'at', '2026-12-16 14:35', 'open the calendar', 'task', ()),
    ('in an hour open the calendar', 'at', '2026-12-16 15:30', 'open the calendar', 'task', ()),
    ('in 2 hours shut down', 'at', '2026-12-16 16:30', 'shut down', 'task', ()),
    ('after 30 minutes lock the screen', 'at', '2026-12-16 15:00', 'lock the screen', 'task', ()),
    ('in 1 day remind me to call', 'at', '2026-12-17 14:30', 'call', 'notify', ()),
    ('in 3 hours and 15 minutes pause the render', 'at', '2026-12-16 17:45', 'pause the render', 'task', ()),
    ('in ten minutes mute everything', 'at', '2026-12-16 14:40', 'mute everything', 'task', ()),
    ('in twenty five minutes stop recording', 'at', '2026-12-16 14:55', 'stop recording', 'task', ()),
    ('in forty-five minutes check the oven', 'at', '2026-12-16 15:15', 'check the oven', 'task', ()),
    ('at 3pm open the report', 'at', '2026-12-16 15:00', 'open the report', 'task', ()),
    ('at 3:15 pm open the report', 'at', '2026-12-16 15:15', 'open the report', 'task', ()),
    ('at 3.30pm open the report', 'at', '2026-12-16 15:30', 'open the report', 'task', ()),
    ('at 15:45 open the report', 'at', '2026-12-16 15:45', 'open the report', 'task', ()),
    ('at 0:30 lock the screen', 'at', '2026-12-17 00:30', 'lock the screen', 'task', ()),
    ('at 11pm shut down', 'at', '2026-12-16 23:00', 'shut down', 'task', ()),
    ('at 6am open the news', 'at', '2026-12-17 06:00', 'open the news', 'task', ()),
    ('at half past 5 start dinner', 'at', '2026-12-16 17:30', 'start dinner', 'task', ()),
    ('at quarter past 6 start dinner', 'at', '2026-12-16 18:15', 'start dinner', 'task', ()),
    ('at quarter to 7 leave for the gym', 'at', '2026-12-16 18:45', 'leave for the gym', 'task', ()),
    ("at 5 o'clock lock the screen", 'at', '2026-12-16 17:00', 'lock the screen', 'task', ()),
    ("at 9 o'clock tomorrow open the diary", 'at', '2026-12-17 09:00', 'open the diary', 'task', ()),
    ('by 5pm export the sequence', 'at', '2026-12-16 17:00', 'export the sequence', 'task', ()),
    ('around 4pm check mail', 'at', '2026-12-16 16:00', 'check mail', 'task', ()),
    ('tomorrow at noon remind me to eat', 'at', '2026-12-17 12:00', 'eat', 'notify', ()),
    ('tomorrow at midnight lock the screen', 'at', '2026-12-17 00:00', 'lock the screen', 'task', ()),
    ('tomorrow evening remind me to call mom', 'at', '2026-12-17 18:00', 'call mom', 'notify', ()),
    ('tomorrow afternoon remind me to send the file', 'at', '2026-12-17 14:00', 'send the file', 'notify', ()),
    ('tomorrow night at 10 shut down', 'at', '2026-12-17 22:00', 'shut down', 'task', ()),
    ('day after tomorrow at 10am open the stream', 'at', '2026-12-18 10:00', 'open the stream', 'task', ()),
    ('the day after tomorrow remind me to pay rent', 'at', '2026-12-18 09:00', 'pay rent', 'notify', ()),
    ('tmrw 8am open slack', 'at', '2026-12-17 08:00', 'open slack', 'task', ()),
    ('on monday remind me to submit the form', 'at', '2026-12-21 09:00', 'submit the form', 'notify', ()),
    ('on tuesday at 4pm export', 'at', '2026-12-22 16:00', 'export', 'task', ()),
    ('next tuesday at 11am start the render', 'at', '2026-12-22 11:00', 'start the render', 'task', ()),
    ('this friday at 5pm remind me to leave early', 'at', '2026-12-18 17:00', 'leave early', 'notify', ()),
    ('coming sunday at 8pm plan the week', 'at', '2026-12-20 20:00', 'plan the week', 'task', ()),
    ('next sunday remind me to call mom', 'at', '2026-12-27 09:00', 'call mom', 'notify', ('next_weekday',)),
    ('on wed at 10 open the audit', 'at', '2026-12-23 10:00', 'open the audit', 'task', ()),
    ('sat 9am open the playlist', 'at', '2026-12-19 09:00', 'open the playlist', 'task', ()),
    ('on the 20th at 3pm remind me to pay', 'at', '2026-12-20 15:00', 'pay', 'notify', ()),
    ('on 3 january at 9am remind me to renew', 'at', '2027-01-03 09:00', 'renew', 'notify', ()),
    ('on january 3rd at 9am remind me to renew', 'at', '2027-01-03 09:00', 'renew', 'notify', ()),
    ('on 3rd jan at 9 remind me to renew', 'at', '2027-01-03 09:00', 'renew', 'notify', ()),
    ('on 31 december at 11:59pm remind me to celebrate', 'at', '2026-12-31 23:59', 'celebrate', 'notify', ()),
    ('on 15 march 2027 at 10am remind me to file', 'at', '2027-03-15 10:00', 'file', 'notify', ()),
    ('on 2027-01-15 at 10am open the report', 'at', '2027-01-15 10:00', 'open the report', 'task', ()),
    ('remind me on friday at 6 to pick up the parcel', 'at', '2026-12-18 18:00', 'pick up the parcel', 'notify', ()),
    ('remind me tonight to lock the door', 'at', '2026-12-16 21:00', 'lock the door', 'notify', ()),
    ('remind me this evening to water the plants', 'at', '2026-12-16 18:00', 'water the plants', 'notify', ()),
    ('remind me next week to renew the domain', 'at', '2026-12-21 09:00', 'renew the domain', 'notify', ()),
    ('remind me at noon to eat', 'at', '2026-12-17 12:00', 'eat', 'notify', ()),
    ('remind me at midnight to sleep', 'at', '2026-12-17 00:00', 'sleep', 'notify', ()),
    ('remind me in 2 hours to take a break', 'at', '2026-12-16 16:30', 'take a break', 'notify', ()),
    ('remind me in an hour and a half to stretch', 'at', '2026-12-16 16:00', 'stretch', 'notify', ()),
    ('remind me tomorrow at 7am to take the vitamins', 'at', '2026-12-17 07:00', 'take the vitamins', 'notify', ()),
    ('remind me about the meeting at 4pm', 'at', '2026-12-16 16:00', 'the meeting', 'notify', ()),
    ('remind me that the invoice is due at 5pm', 'at', '2026-12-16 17:00', 'the invoice is due', 'notify', ()),
    ('please remind me to call dad at 8pm', 'at', '2026-12-16 20:00', 'call dad', 'notify', ()),
    ('can you remind me to buy milk in 30 minutes', 'at', '2026-12-16 15:00', 'buy milk', 'notify', ()),
    ('hey nimbus remind me in 10 minutes to check the oven', 'at', '2026-12-16 14:40', 'check the oven', 'notify', ()),
    ('schedule this for tomorrow at 6pm open obs', 'at', '2026-12-17 18:00', 'open obs', 'task', ()),
    ('schedule a job to export the sequence tomorrow at 9am', 'at', '2026-12-17 09:00', 'export the sequence', 'task', ()),
    ('set a reminder for 5pm to call the vendor', 'at', '2026-12-16 17:00', 'call the vendor', 'notify', ()),
    ('set a reminder to stretch in 15 minutes', 'at', '2026-12-16 14:45', 'stretch', 'notify', ()),
    ('set an alarm for 6:45 am', 'at', '2026-12-17 06:45', 'Alarm', 'notify', ()),
    ('alarm at 7', 'at', '2026-12-17 07:00', 'Alarm', 'notify', ()),
    ('wake me up tomorrow at 6', 'at', '2026-12-17 06:00', 'Wake up', 'notify', ()),
    ('wake me up in 8 hours', 'at', '2026-12-16 22:30', 'Wake up', 'notify', ()),
    ('notify me in 5 minutes to check the build', 'at', '2026-12-16 14:35', 'check the build', 'notify', ()),
    ('ping me at 4pm to join the call', 'at', '2026-12-16 16:00', 'join the call', 'notify', ()),
    ('alert me tomorrow at 8am about the shoot', 'at', '2026-12-17 08:00', 'the shoot', 'notify', ()),
    ('reminder at 5pm to call the printer', 'at', '2026-12-16 17:00', 'call the printer', 'notify', ()),
    ('reminder in 20 minutes to check the dryer', 'at', '2026-12-16 14:50', 'check the dryer', 'notify', ()),
    ('5 minute baad music pause kar do', 'at', '2026-12-16 14:35', 'music pause kar do', 'task', ()),
    ('1 ghante baad laptop lock kar do', 'at', '2026-12-16 15:30', 'laptop lock kar do', 'task', ()),
    ('dedh ghante mein slack kholo', 'at', '2026-12-16 16:00', 'slack kholo', 'task', ()),
    ('aadha ghanta baad chai ka reminder', 'at', '2026-12-16 15:00', 'chai', 'notify', ()),
    ('2 ghante baad mujhe yaad dilana ki dawai leni hai', 'at', '2026-12-16 16:30', 'dawai leni hai', 'notify', ()),
    ('kal subah 7 baje alarm laga do', 'at', '2026-12-17 07:00', 'Alarm', 'notify', ()),
    ('kal shaam 6 baje meeting ka reminder', 'at', '2026-12-17 18:00', 'meeting', 'notify', ()),
    ('parso dopahar 2 baje premiere export karo', 'at', '2026-12-18 14:00', 'premiere export karo', 'task', ()),
    ('aaj raat 10 baje music band kar do', 'at', '2026-12-16 22:00', 'music band kar do', 'task', ()),
    ('paanch minute baad gaana band karo', 'at', '2026-12-16 14:35', 'gaana band karo', 'task', ()),
    ('das minute mein screen lock karo', 'at', '2026-12-16 14:40', 'screen lock karo', 'task', ()),
    ('saade 9 baje reminder', 'at', '2026-12-16 21:30', '', 'notify', ('what',)),
    ('sava 5 baje chai', 'at', '2026-12-16 17:15', 'chai', 'task', ()),
    ('paune 6 baje meeting', 'at', '2026-12-16 17:45', 'meeting', 'task', ()),
    ('dedh baje lunch', 'at', '2026-12-17 01:30', 'lunch', 'task', ('am_or_pm',)),
    ('shaam 6 baje ghar ke liye nikalna yaad dilana', 'at', '2026-12-16 18:00', 'ghar ke liye nikalna', 'notify', ()),
    ('kal subah 9 baje meeting mein jana yaad dilao', 'at', '2026-12-17 09:00', 'meeting mein jana', 'notify', ()),
    ('2 din baad invoice bhejo', 'at', '2026-12-18 14:30', 'invoice bhejo', 'task', ()),
    ('1 hafte baad report bhejo', 'at', '2026-12-23 14:30', 'report bhejo', 'task', ()),
    ('tomorrow 8 baje alarm', 'at', '2026-12-17 08:00', 'Alarm', 'notify', ()),
]

RECURRING = [
    ('remind me to drink water every 2 hours', 'interval', 7200, '2026-12-16 16:30', '2026-12-16 16:30', 'drink water', 'notify', (), {}),
    ('every day at 8am open slack', 'rrule', 'FREQ=DAILY;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'open slack', 'task', (), {}),
    ('every weekday at 9 open my work layout', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open my work layout', 'task', (), {}),
    ('every weekend at 10am clean the downloads folder', 'rrule', 'FREQ=WEEKLY;BYDAY=SA,SU;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2026-12-19 10:00', '2026-12-19 10:00', 'clean the downloads folder', 'task', (), {}),
    ('every monday at 9 start the standup notes', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-21 09:00', '2026-12-21 09:00', 'start the standup notes', 'task', (), {}),
    ('every mon, wed and fri at 7am open the gym playlist', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=7;BYMINUTE=0;BYSECOND=0', '2026-12-18 07:00', '2026-12-18 07:00', 'open the gym playlist', 'task', (), {}),
    ('every other day at 6pm back up the project', 'rrule', 'FREQ=DAILY;INTERVAL=2;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-16 18:00', '2026-12-16 18:00', 'back up the project', 'task', (), {}),
    ('every other week on friday at 5pm export the invoice', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=FR;BYHOUR=17;BYMINUTE=0;BYSECOND=0', '2026-12-18 17:00', '2026-12-18 17:00', 'export the invoice', 'task', (), {}),
    ('every 2 weeks open the reports folder', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=WE;BYHOUR=14;BYMINUTE=30;BYSECOND=0', '2026-12-30 14:30', '2026-12-30 14:30', 'open the reports folder', 'task', (), {}),
    ('every 15 minutes check the render queue', 'interval', 900, '2026-12-16 14:45', '2026-12-16 14:45', 'check the render queue', 'task', (), {}),
    ('every 90 minutes stand up', 'interval', 5400, '2026-12-16 16:00', '2026-12-16 16:00', 'stand up', 'task', (), {}),
    ('every hour remind me to stretch', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', 'stretch', 'notify', (), {}),
    ('hourly check the backup', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', 'check the backup', 'task', (), {}),
    ('daily at 9pm turn off the monitors', 'rrule', 'FREQ=DAILY;BYHOUR=21;BYMINUTE=0;BYSECOND=0', '2026-12-16 21:00', '2026-12-16 21:00', 'turn off the monitors', 'task', (), {}),
    ('weekly on sunday at 8pm plan the week', 'rrule', 'FREQ=WEEKLY;BYDAY=SU;BYHOUR=20;BYMINUTE=0;BYSECOND=0', '2026-12-20 20:00', '2026-12-20 20:00', 'plan the week', 'task', (), {}),
    ('monthly on the 1st at 9am export invoices', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-01 09:00', '2027-01-01 09:00', 'export invoices', 'task', (), {}),
    ('every month on the 15th at 10am send the report', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=15;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2027-01-15 10:00', '2027-01-15 10:00', 'send the report', 'task', (), {}),
    ('on the first monday of every month at 9am run the audit', 'rrule', 'FREQ=MONTHLY;BYDAY=1MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-04 09:00', '2027-01-04 09:00', 'run the audit', 'task', (), {}),
    ('every last friday at 4pm clean the desktop', 'rrule', 'FREQ=MONTHLY;BYDAY=-1FR;BYHOUR=16;BYMINUTE=0;BYSECOND=0', '2026-12-25 16:00', '2026-12-25 16:00', 'clean the desktop', 'task', (), {}),
    ('every year on 25 december at 8am play carols', 'rrule', 'FREQ=YEARLY;BYMONTH=12;BYMONTHDAY=25;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-25 08:00', '2026-12-25 08:00', 'play carols', 'task', (), {}),
    ('every weekday at 9 until friday open my work layout', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open my work layout', 'task', (), {'until': '2026-12-18 23:59:59'}),
    ('every day for 5 days at 8pm do a push up reminder', 'rrule', 'FREQ=DAILY;BYHOUR=20;BYMINUTE=0;BYSECOND=0', '2026-12-16 20:00', '2026-12-16 20:00', 'do a push up reminder', 'task', (), {'count': 5}),
    ('every day at 9am 3 times open the diary', 'rrule', 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the diary', 'task', (), {'count': 3}),
    ('twice remind me every hour', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', '', 'notify', ('what',), {'count': 2}),
    ('every second tuesday at 10 open reports', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2026-12-22 10:00', '2026-12-22 10:00', 'open reports', 'task', (), {}),
    ('every other tuesday', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-22 09:00', '2026-12-22 09:00', '', 'task', ('what',), {}),
    ('every first monday at 9am open the invoices', 'rrule', 'FREQ=MONTHLY;BYDAY=1MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-04 09:00', '2027-01-04 09:00', 'open the invoices', 'task', (), {}),
    ('every tuesday and thursday at 6pm go to the gym', 'rrule', 'FREQ=WEEKLY;BYDAY=TU,TH;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-17 18:00', '2026-12-17 18:00', 'go to the gym', 'task', (), {}),
    ('on weekdays at 7:30 am open the news', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=7;BYMINUTE=30;BYSECOND=0', '2026-12-17 07:30', '2026-12-17 07:30', 'open the news', 'task', (), {}),
    ('on weekends at 10 sleep in', 'rrule', 'FREQ=WEEKLY;BYDAY=SA,SU;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2026-12-19 10:00', '2026-12-19 10:00', 'sleep in', 'task', (), {}),
    ('weekdays at 8 am start the commute playlist', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'start the commute playlist', 'task', (), {}),
    ('mondays at 9 open standup', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-21 09:00', '2026-12-21 09:00', 'open standup', 'task', (), {}),
    ('every night at 11 lock the screen', 'rrule', 'FREQ=DAILY;BYHOUR=23;BYMINUTE=0;BYSECOND=0', '2026-12-16 23:00', '2026-12-16 23:00', 'lock the screen', 'task', (), {}),
    ('every morning open my diary', 'rrule', 'FREQ=DAILY;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'open my diary', 'task', (), {}),
    ('every evening at 7 remind me to walk', 'rrule', 'FREQ=DAILY;BYHOUR=19;BYMINUTE=0;BYSECOND=0', '2026-12-16 19:00', '2026-12-16 19:00', 'walk', 'notify', (), {}),
    ('every 3 days at 8am water the plants', 'rrule', 'FREQ=DAILY;INTERVAL=3;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'water the plants', 'task', (), {}),
    ('every 6 months remind me to renew', 'rrule', 'FREQ=MONTHLY;INTERVAL=6;BYMONTHDAY=16;BYHOUR=14;BYMINUTE=30;BYSECOND=0', '2027-06-16 14:30', '2027-06-16 14:30', 'renew', 'notify', (), {}),
    ('biweekly on friday at 4 send a report', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=FR;BYHOUR=16;BYMINUTE=0;BYSECOND=0', '2026-12-18 16:00', '2026-12-18 16:00', 'send a report', 'task', ('biweekly',), {}),
    ('every day until 25 december at 9am open advent', 'rrule', 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open advent', 'task', (), {'until': '2026-12-25 23:59:59'}),
    ('every day from tomorrow at 9am open the log', 'rrule', 'FREQ=DAILY;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the log', 'task', (), {}),
    ('every month on the 31st at 9am export invoices', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=31;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-31 09:00', '2026-12-31 09:00', 'export invoices', 'task', (), {}),
    ('every month on the last day at 6pm close the books', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-31 18:00', '2026-12-31 18:00', 'close the books', 'task', (), {}),
    ('every weekday at 9 for 2 weeks open the log', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the log', 'task', (), {'until': '2026-12-31 09:00'}),
    ('every friday until next month at 5pm export', 'rrule', 'FREQ=WEEKLY;BYDAY=FR;BYHOUR=17;BYMINUTE=0;BYSECOND=0', '2026-12-18 17:00', '2026-12-18 17:00', 'export', 'task', (), {'until': '2027-01-01 23:59:59'}),
    ('every 2 hours until 8pm check the render', 'interval', 7200, '2026-12-16 16:30', '2026-12-16 16:30', 'check the render', 'task', (), {'until': '2026-12-16 20:00'}),
    ('remind me every hour 5 times to drink water', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', 'drink water', 'notify', (), {'count': 5}),
    ('remind me every day at 9:15 to take pills', 'rrule', 'FREQ=DAILY;BYHOUR=9;BYMINUTE=15;BYSECOND=0', '2026-12-17 09:15', '2026-12-17 09:15', 'take pills', 'notify', (), {}),
    ('every day at 7:30am check the weather', 'rrule', 'FREQ=DAILY;BYHOUR=7;BYMINUTE=30;BYSECOND=0', '2026-12-17 07:30', '2026-12-17 07:30', 'check the weather', 'task', (), {}),
    ('every day at 6pm 3 times remind me to walk', 'rrule', 'FREQ=DAILY;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-16 18:00', '2026-12-16 18:00', 'walk', 'notify', (), {'count': 3}),
    ('daily at 8am open my planner', 'rrule', 'FREQ=DAILY;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'open my planner', 'task', (), {}),
    ('every weekday at 8:45 open the dashboard', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=8;BYMINUTE=45;BYSECOND=0', '2026-12-17 08:45', '2026-12-17 08:45', 'open the dashboard', 'task', (), {}),
    ('every weekday morning open slack', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'open slack', 'task', (), {}),
    ('every weekday evening shut down', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-16 18:00', '2026-12-16 18:00', 'shut down', 'task', (), {}),
    ('every saturday at 11am clean up the downloads', 'rrule', 'FREQ=WEEKLY;BYDAY=SA;BYHOUR=11;BYMINUTE=0;BYSECOND=0', '2026-12-19 11:00', '2026-12-19 11:00', 'clean up the downloads', 'task', (), {}),
    ('every sunday at 8pm export the weekly report', 'rrule', 'FREQ=WEEKLY;BYDAY=SU;BYHOUR=20;BYMINUTE=0;BYSECOND=0', '2026-12-20 20:00', '2026-12-20 20:00', 'export the weekly report', 'task', (), {}),
    ('every tue and thu at 7pm open the class link', 'rrule', 'FREQ=WEEKLY;BYDAY=TU,TH;BYHOUR=19;BYMINUTE=0;BYSECOND=0', '2026-12-17 19:00', '2026-12-17 19:00', 'open the class link', 'task', (), {}),
    ('every monday wednesday and friday at 6am open the gym playlist', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=6;BYMINUTE=0;BYSECOND=0', '2026-12-18 06:00', '2026-12-18 06:00', 'open the gym playlist', 'task', (), {}),
    ('every mon to fri at 9am open the office layout', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the office layout', 'task', (), {}),
    ('every monday to friday at 5:30pm lock the screen', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=17;BYMINUTE=30;BYSECOND=0', '2026-12-16 17:30', '2026-12-16 17:30', 'lock the screen', 'task', (), {}),
    ('on tuesdays and thursdays at 6pm go running', 'rrule', 'FREQ=WEEKLY;BYDAY=TU,TH;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-17 18:00', '2026-12-17 18:00', 'go running', 'task', (), {}),
    ('saturdays and sundays at 9am sleep in', 'rrule', 'FREQ=WEEKLY;BYDAY=SA,SU;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-19 09:00', '2026-12-19 09:00', 'sleep in', 'task', (), {}),
    ('every other monday at 10am run the payroll export', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=MO;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2026-12-21 10:00', '2026-12-21 10:00', 'run the payroll export', 'task', (), {}),
    ('every other thursday at 3pm remind me to submit timesheets', 'rrule', 'FREQ=WEEKLY;INTERVAL=2;BYDAY=TH;BYHOUR=15;BYMINUTE=0;BYSECOND=0', '2026-12-17 15:00', '2026-12-17 15:00', 'submit timesheets', 'notify', (), {}),
    ('every third day at 7am water the plants', 'rrule', 'FREQ=DAILY;INTERVAL=3;BYHOUR=7;BYMINUTE=0;BYSECOND=0', '2026-12-17 07:00', '2026-12-17 07:00', 'water the plants', 'task', (), {}),
    ('every 4 hours remind me to drink water', 'interval', 14400, '2026-12-16 18:30', '2026-12-16 18:30', 'drink water', 'notify', (), {}),
    ('every 20 minutes remind me to rest my eyes', 'interval', 1200, '2026-12-16 14:50', '2026-12-16 14:50', 'rest my eyes', 'notify', (), {}),
    ('every 2 hours until 6pm remind me to stand up', 'interval', 7200, '2026-12-16 16:30', '2026-12-16 16:30', 'stand up', 'notify', (), {'until': '2026-12-16 18:00'}),
    ('every 45 minutes check the print queue', 'interval', 2700, '2026-12-16 15:15', '2026-12-16 15:15', 'check the print queue', 'task', (), {}),
    ('every week on friday at 4pm send the report', 'rrule', 'FREQ=WEEKLY;BYDAY=FR;BYHOUR=16;BYMINUTE=0;BYSECOND=0', '2026-12-18 16:00', '2026-12-18 16:00', 'send the report', 'task', (), {}),
    ('every week on monday at 9am open the planner', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-21 09:00', '2026-12-21 09:00', 'open the planner', 'task', (), {}),
    ('every month on the 1st at 9am pay the rent', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-01 09:00', '2027-01-01 09:00', 'pay the rent', 'task', (), {}),
    ('every month on the 28th at 6pm export the invoices', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=28;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-28 18:00', '2026-12-28 18:00', 'export the invoices', 'task', (), {}),
    ('on the last day of every month at 5pm close the books', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=-1;BYHOUR=17;BYMINUTE=0;BYSECOND=0', '2026-12-31 17:00', '2026-12-31 17:00', 'close the books', 'task', (), {}),
    ('on the 15th of every month at 10am send the invoice', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=15;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2027-01-15 10:00', '2027-01-15 10:00', 'send the invoice', 'task', (), {}),
    ('the first monday of every month at 9am open the board report', 'rrule', 'FREQ=MONTHLY;BYDAY=1MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-04 09:00', '2027-01-04 09:00', 'open the board report', 'task', (), {}),
    ('every second friday of the month at 4pm clean the desk', 'rrule', 'FREQ=MONTHLY;BYDAY=2FR;BYHOUR=16;BYMINUTE=0;BYSECOND=0', '2027-01-08 16:00', '2027-01-08 16:00', 'clean the desk', 'task', (), {}),
    ('every year on 14 february at 8am remind me to buy flowers', 'rrule', 'FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=14;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2027-02-14 08:00', '2027-02-14 08:00', 'buy flowers', 'notify', (), {}),
    ('every year on march 3 at 9am remind me to renew', 'rrule', 'FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=3;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-03-03 09:00', '2027-03-03 09:00', 'renew', 'notify', (), {}),
    ('yearly on 1 january at 9am start the new journal', 'rrule', 'FREQ=YEARLY;BYMONTH=1;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-01 09:00', '2027-01-01 09:00', 'start the new journal', 'task', (), {}),
    ('every weekday at 9 until next friday open the log', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the log', 'task', (), {'until': '2026-12-25 23:59:59'}),
    ('every day for 3 days at 8pm remind me to pack', 'rrule', 'FREQ=DAILY;BYHOUR=20;BYMINUTE=0;BYSECOND=0', '2026-12-16 20:00', '2026-12-16 20:00', 'pack', 'notify', (), {'count': 3}),
    ('every weekday at 9am for 2 weeks open the sprint board', 'rrule', 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-17 09:00', '2026-12-17 09:00', 'open the sprint board', 'task', (), {'until': '2026-12-31 09:00'}),
    ('every day at 8am 5 times remind me to take the antibiotic', 'rrule', 'FREQ=DAILY;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-17 08:00', '2026-12-17 08:00', 'take the antibiotic', 'notify', (), {'count': 5}),
    ('every hour 4 times remind me to drink water', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', 'drink water', 'notify', (), {'count': 4}),
    ('every monday at 9am until 31 january open standup', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-21 09:00', '2026-12-21 09:00', 'open standup', 'task', (), {'until': '2027-01-31 23:59:59'}),
    ('roz subah 7 baje news kholo', 'rrule', 'FREQ=DAILY;BYHOUR=7;BYMINUTE=0;BYSECOND=0', '2026-12-17 07:00', '2026-12-17 07:00', 'news kholo', 'task', (), {}),
    ('roz shaam 6 baje laptop lock kar do', 'rrule', 'FREQ=DAILY;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-16 18:00', '2026-12-16 18:00', 'laptop lock kar do', 'task', (), {}),
    ('har somvar subah 9 baje standup kholo', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2026-12-21 09:00', '2026-12-21 09:00', 'standup kholo', 'task', (), {}),
    ('har ravivar raat 8 baje backup chalao', 'rrule', 'FREQ=WEEKLY;BYDAY=SU;BYHOUR=20;BYMINUTE=0;BYSECOND=0', '2026-12-20 20:00', '2026-12-20 20:00', 'backup chalao', 'task', (), {}),
    ('har hafte shukravar 5 baje report bhejo', 'rrule', 'FREQ=WEEKLY;BYDAY=FR;BYHOUR=17;BYMINUTE=0;BYSECOND=0', '2026-12-18 17:00', '2026-12-18 17:00', 'report bhejo', 'task', (), {}),
    ('har mahine 1 tarikh ko invoice export karo', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-01 09:00', '2027-01-01 09:00', 'invoice export karo', 'task', (), {}),
    ('har ghante paani peene ka reminder', 'interval', 3600, '2026-12-16 15:30', '2026-12-16 15:30', 'paani peene', 'notify', (), {}),
    ('har 2 ghante mein stretch karo', 'interval', 7200, '2026-12-16 16:30', '2026-12-16 16:30', 'stretch karo', 'task', (), {}),
]

EVENTS = [
    ('when my render finishes shut down', 'event', ('job_finished', {'name': 'render'}, True), 'shut down', 'task', ()),
    ('shut down when the export finishes', 'event', ('job_finished', {'name': 'export'}, True), 'shut down', 'task', ()),
    ('whenever I plug in a USB open the backup folder', 'event', ('usb_plugged', {}, False), 'open the backup folder', 'task', ()),
    ('when I open Premiere set the layout to editing', 'event', ('app_opened', {'name': 'Premiere'}, True), 'set the layout to editing', 'task', ()),
    ('when the battery drops below 20% turn on power saver', 'event', ('battery_below', {'level': '20'}, True), 'turn on power saver', 'task', ()),
    ('when the download finishes open the folder', 'event', ('download_finished', {}, True), 'open the folder', 'task', ()),
    ('when render finishes shut down but first in 5 minutes warn me', 'event', ('job_finished', {'name': 'render'}, True), 'shut down but first in 5 minutes warn me', 'task', ('event_plus_time',)),
    ('when I connect to wifi OfficeNet open vpn', 'event', ('wifi_joined', {'ssid': 'OfficeNet'}, True), 'open vpn', 'task', ()),
    ('every time I open Chrome remind me to take a break', 'event', ('app_opened', {'name': 'Chrome'}, False), 'take a break', 'notify', ()),
    ('after my export finishes pause the music', 'event', ('job_finished', {'name': 'export'}, True), 'pause the music', 'task', ()),
    ('once the download finishes play a sound', 'event', ('download_finished', {}, True), 'play a sound', 'task', ()),
    ('when firefox closes lock the screen', 'event', ('process_exit', {'name': 'firefox'}, True), 'lock the screen', 'task', ()),
    ('jab render khatam ho jaye laptop band kar do', 'event', ('job_finished', {'name': 'render'}, True), 'laptop band kar do', 'task', ()),
    ('jab download khatam ho jaye folder kholo', 'event', ('download_finished', {}, True), 'folder kholo', 'task', ()),
]


# More Hinglish (Roman Hindi): relative, clock, dayparts, repeats, events.
ONE_SHOT += [
    ('kal subah 6 baje uthana', 'at', '2026-12-17 06:00', 'uthana', 'task', ()),
    ('kal raat 11 baje laptop band kar do', 'at', '2026-12-17 23:00', 'laptop band kar do', 'task', ()),
    ('aaj shaam 5 baje meeting ka reminder', 'at', '2026-12-16 17:00', 'meeting', 'notify', ()),
    ('parso subah 8 baje export karo', 'at', '2026-12-18 08:00', 'export karo', 'task', ()),
    ('10 minute baad chai ka reminder', 'at', '2026-12-16 14:40', 'chai', 'notify', ()),
    ('20 minute mein screen lock kar do', 'at', '2026-12-16 14:50', 'screen lock kar do', 'task', ()),
    ('ek ghante baad music band kar do', 'at', '2026-12-16 15:30', 'music band kar do', 'task', ()),
    ('do ghante baad mujhe yaad dilana ki bijli ka bill bharna hai', 'at', '2026-12-16 16:30', 'bijli ka bill bharna hai', 'notify', ()),
    ('teen din baad invoice bhejo', 'at', '2026-12-19 14:30', 'invoice bhejo', 'task', ()),
    ('dhai ghante baad render check karo', 'at', '2026-12-16 17:00', 'render check karo', 'task', ()),
    ('sava ghante baad lock kar do', 'at', '2026-12-16 15:45', 'lock kar do', 'task', ()),
    ('paune do ghante baad slack kholo', 'at', '2026-12-16 16:15', 'slack kholo', 'task', ()),
    ('raat 10 baje music band kar do', 'at', '2026-12-16 22:00', 'music band kar do', 'task', ()),
    ('subah 7 baje news chalao', 'at', '2026-12-17 07:00', 'news chalao', 'task', ()),
    ('shaam 7 baje yaad dilana ki gym jana hai', 'at', '2026-12-16 19:00', 'gym jana hai', 'notify', ()),
    ('dopahar 1 baje lunch ka reminder', 'at', '2026-12-17 13:00', 'lunch', 'notify', ()),
    ('kal subah 9 baje mujhe yaad dilana ki dentist jana hai', 'at', '2026-12-17 09:00', 'dentist jana hai', 'notify', ()),
    ('aaj raat 8 baje yaad dilao ki dawai leni hai', 'at', '2026-12-16 20:00', 'dawai leni hai', 'notify', ()),
    ('paune do ghante baad slack kholo', 'at', '2026-12-16 16:15', 'slack kholo', 'task', ()),
    ('sava do ghante baad slack kholo', 'at', '2026-12-16 16:45', 'slack kholo', 'task', ()),
]

RECURRING += [
    ('har somvar subah 8 baje standup kholo', 'rrule', 'FREQ=WEEKLY;BYDAY=MO;BYHOUR=8;BYMINUTE=0;BYSECOND=0', '2026-12-21 08:00', '2026-12-21 08:00', 'standup kholo', 'task', (), {}),
    ('har mangalvar aur guruvar shaam 6 baje gym playlist chalao', 'rrule', 'FREQ=WEEKLY;BYDAY=TU,TH;BYHOUR=18;BYMINUTE=0;BYSECOND=0', '2026-12-17 18:00', '2026-12-17 18:00', 'gym playlist chalao', 'task', (), {}),
    ('har shanivar subah 10 baje downloads saaf karo', 'rrule', 'FREQ=WEEKLY;BYDAY=SA;BYHOUR=10;BYMINUTE=0;BYSECOND=0', '2026-12-19 10:00', '2026-12-19 10:00', 'downloads saaf karo', 'task', (), {}),
    ('har din raat 11 baje laptop lock kar do', 'rrule', 'FREQ=DAILY;BYHOUR=23;BYMINUTE=0;BYSECOND=0', '2026-12-16 23:00', '2026-12-16 23:00', 'laptop lock kar do', 'task', (), {}),
    ('rozana subah 6 baje alarm laga do', 'rrule', 'FREQ=DAILY;BYHOUR=6;BYMINUTE=0;BYSECOND=0', '2026-12-17 06:00', '2026-12-17 06:00', 'Alarm', 'notify', (), {}),
    ('har hafte itwar shaam 5 baje weekly report bhejo', 'rrule', 'FREQ=WEEKLY;BYDAY=SU;BYHOUR=17;BYMINUTE=0;BYSECOND=0', '2026-12-20 17:00', '2026-12-20 17:00', 'weekly report bhejo', 'task', (), {}),
    ('har mahine 15 tarikh ko rent ka reminder', 'rrule', 'FREQ=MONTHLY;BYMONTHDAY=15;BYHOUR=9;BYMINUTE=0;BYSECOND=0', '2027-01-15 09:00', '2027-01-15 09:00', 'rent', 'notify', (), {}),
    ('har 30 minute mein paani peene ka reminder', 'interval', 1800, '2026-12-16 15:00', '2026-12-16 15:00', 'paani peene', 'notify', (), {}),
]

EVENTS += [
    ('jab export khatam ho jaye pc band kar do', 'event', ('job_finished', {'name': 'export'}, True), 'pc band kar do', 'task', ()),
    ('jab mera render khatam ho jaye mujhe batao', 'event', ('job_finished', {'name': 'render'}, True), 'mujhe batao', 'task', ()),
    ('jaise hi download khatam ho jaye folder kholo', 'event', ('download_finished', {}, True), 'folder kholo', 'task', ()),
]


class TestTables(unittest.TestCase):
    def test_one_shot_table(self):
        self.assertGreaterEqual(len(ONE_SHOT), 140)
        for phrase, _, when, request, kind, amb in ONE_SHOT:
            with self.subTest(phrase=phrase):
                r = ok(phrase)
                sp = r.spec
                self.assertEqual(sp.trigger.kind, "at")
                self.assertAlmostEqual(sp.trigger.at, L(when), delta=0.6)
                self.assertEqual(sp.request, request)
                self.assertEqual(sp.kind.value, kind)
                self.assertEqual(tuple(r.ambiguous), amb)
                self.assertEqual(sp.tz, TZ)
                self.assertTrue(sp.human.endswith("Say 'move it' to change."))

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_recurring_table(self):
        self.assertGreaterEqual(len(RECURRING), 90)
        for row in RECURRING:
            phrase, what, rule, start, nxt, request, kind, amb, extra = row
            with self.subTest(phrase=phrase):
                r = ok(phrase)
                sp = r.spec
                t = sp.trigger
                if what == "interval":
                    self.assertEqual(t.kind, "interval")
                    self.assertEqual(t.interval_s, rule)
                else:
                    self.assertEqual(t.kind, "rrule")
                    self.assertEqual(t.rrule, rule)
                self.assertAlmostEqual(t.dtstart, L(start), delta=0.6)
                self.assertAlmostEqual(compute_next(t, TZ, NOW.timestamp()), L(nxt), delta=0.6)
                self.assertEqual(t.count, extra.get("count"))
                if "until" in extra:
                    self.assertAlmostEqual(t.until, L(extra["until"]), delta=0.6)
                else:
                    self.assertIsNone(t.until)
                self.assertEqual(sp.request, request)
                self.assertEqual(sp.kind.value, kind)
                self.assertEqual(tuple(r.ambiguous), amb)
                self.assertTrue(t.recurring)
                t.validate()

    def test_event_table(self):
        for phrase, _, (etype, match, once), request, kind, amb in EVENTS:
            with self.subTest(phrase=phrase):
                r = ok(phrase)
                t = r.spec.trigger
                self.assertEqual(t.kind, "event")
                self.assertEqual(t.event["type"], etype)
                self.assertEqual(t.event["match"], match)
                self.assertEqual(t.event["once"], once)
                self.assertEqual(r.spec.request, request)
                self.assertEqual(r.spec.kind.value, kind)
                self.assertEqual(tuple(r.ambiguous), amb)
                t.validate()

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_stored_request_never_reschedules_itself(self):
        # The stored request must not parse as a schedule again (the runner skips scheduler.match for it as well).
        rows = [(r[0], r[3]) for r in ONE_SHOT] + [(r[0], r[5]) for r in RECURRING] + [(r[0], r[3]) for r in EVENTS]
        checked = 0
        for phrase, req in rows:
            if not req or "event_plus_time" in phrase or phrase.startswith("when render finishes shut down but"):
                continue
            with self.subTest(phrase=phrase):
                self.assertIsNone(P.parse(req, now=NOW, tz=TZ), req)
                self.assertFalse(P.is_schedulable(req, NOW, TZ))
                checked += 1
        self.assertGreater(checked, 200)

    def test_total_phrase_count(self):
        self.assertGreaterEqual(len(ONE_SHOT) + len(RECURRING) + len(EVENTS), 250)


class TestNotSchedulable(unittest.TestCase):
    def test_plain_commands_are_left_alone(self):
        for t in ["pause the music", "what time is it", "open spotify", "tomorrow", "whats the weather tomorrow",
                  "play track 5", "set the volume to 50", "turn on the night light", "hello", "", "   ",
                  "what is the capital of france", "sleep in", "increase brightness to 100%", "open the second tab",
                  "remind me in 0 minutes to call", "mute for a while", "what did I do yesterday", "was it on 30 february"]:
            with self.subTest(t=t):
                self.assertIsNone(P.parse(t, now=NOW, tz=TZ))

    def test_timers_stay_with_the_island(self):
        for t in ["set a timer for 10 minutes", "set a 5 minute timer", "start a timer for 2 hours",
                  "10 minute baad timer", "timer for 90 seconds"]:
            with self.subTest(t=t):
                self.assertIsNone(P.parse(t, now=NOW, tz=TZ))

    def test_timer_with_an_action_is_a_job(self):
        r = ok("set a timer for 20 minutes then pause the music")
        self.assertEqual(r.spec.request, "pause the music")
        self.assertAlmostEqual(r.spec.trigger.at, NOW.timestamp() + 1200, delta=0.6)

    def test_no_network(self):
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
            for t in ["in 5 minutes open slack", "tomorrow at 6pm remind me to call", "kal subah 7 baje alarm",
                      "when my render finishes shut down"]:
                self.assertIsNotNone(P.parse(t, now=NOW, tz=TZ))


class TestErrors(unittest.TestCase):
    def assertRejects(self, text, now=NOW, tz=TZ, contains=None):
        with self.assertRaises(ValidationError) as cm:
            P.parse(text, now=now, tz=tz)
        if contains:
            self.assertIn(contains, str(cm.exception).lower())

    def test_past_and_impossible(self):
        self.assertRejects("remind me yesterday to call", contains="past")
        self.assertRejects("remind me on 30 february to call", contains="not a real date")
        self.assertRejects("on 31 april remind me to pay", contains="not a real date")
        self.assertRejects("remind me on 1 january 2020 to call", contains="passed")
        self.assertRejects("remind me this morning to stretch", contains="passed")
        self.assertRejects("remind me this afternoon to stretch", contains="passed")
        self.assertRejects("remind me on 2020-05-05 at 9am to x", contains="passed")

    def test_too_far(self):
        self.assertRejects("in 10 years remind me to renew", contains="five years")
        self.assertRejects("on 1 january 2040 remind me to call", contains="five years")

    def test_interval_too_short(self):
        self.assertRejects("every 30 seconds ping the server", contains="minute")
        self.assertRejects("every 10 seconds check", contains="minute")
        self.assertRejects("every second check", contains="minute")

    def test_minimum_interval_follows_configure(self):
        old = model.MIN_INTERVAL_S
        try:
            model.configure(min_interval_s=600)
            self.assertRejects("every 5 minutes check the queue", contains="minute")
            self.assertIsNotNone(P.parse("every 15 minutes check the queue", now=NOW, tz=TZ))
        finally:
            model.configure(min_interval_s=old)

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_end_before_start(self):
        self.assertRejects("every day at 9am until yesterday open x", contains="")

    def test_unknown_tz(self):
        with self.assertRaises(ValidationError):
            P.parse("in 5 minutes open x", now=NOW, tz="Mars/Olympus")


class TestAmbiguity(unittest.TestCase):
    def test_bare_hour_far_away_asks_am_or_pm(self):
        now = datetime(2026, 12, 16, 21, 0, tzinfo=ZoneInfo(TZ))
        r = ok("at 7 pause the music", now)
        self.assertEqual(r.ambiguous, ["am_or_pm"])
        self.assertEqual(len(r.alternatives), 2)
        self.assertIn(" or ", r.question)
        self.assertEqual(r.spec.trigger.at, L("2026-12-17 07:00"))
        morning = r.pick("the morning one")
        evening = r.pick("evening")
        self.assertEqual(morning.spec.trigger.at, L("2026-12-17 07:00"))
        self.assertEqual(evening.spec.trigger.at, L("2026-12-17 19:00"))
        self.assertEqual(evening.spec.request, "pause the music")
        self.assertEqual(evening.ambiguous, [])
        self.assertEqual(r.pick("first").spec.trigger.at, L("2026-12-17 07:00"))
        self.assertEqual(r.pick("the second").spec.trigger.at, L("2026-12-17 19:00"))
        self.assertIsNone(r.pick("whatever"))

    def test_bare_hour_near_is_not_asked(self):
        for t, expect in [("at 9 open mail", "2026-12-16 21:00"), ("at 3 open mail", "2026-12-16 15:00"),
                          ("at 6 open mail", "2026-12-16 18:00")]:
            with self.subTest(t=t):
                r = ok(t)
                self.assertEqual(r.ambiguous, [])
                self.assertEqual(r.spec.trigger.at, L(expect))

    def test_hint_words_remove_the_question(self):
        now = datetime(2026, 12, 16, 21, 0, tzinfo=ZoneInfo(TZ))
        for t, expect in [("at 7 in the morning open mail", "2026-12-17 07:00"), ("at 7 in the evening open mail", "2026-12-17 19:00"),
                          ("at 7am open mail", "2026-12-17 07:00"), ("at 19:00 open mail", "2026-12-17 19:00"),
                          ("alarm at 7", "2026-12-17 07:00")]:
            with self.subTest(t=t):
                r = ok(t, now)
                self.assertEqual(r.ambiguous, [])
                self.assertEqual(r.spec.trigger.at, L(expect))

    def test_next_weekday_in_the_same_week(self):
        r = ok("next friday at 3pm remind me to book flights")
        self.assertEqual(r.ambiguous, ["next_weekday"])
        self.assertEqual(r.spec.trigger.at, L("2026-12-25 15:00"))
        self.assertEqual([a.spec.trigger.at for a in r.alternatives], [L("2026-12-18 15:00"), L("2026-12-25 15:00")])
        self.assertEqual(r.pick("this one").spec.trigger.at, L("2026-12-18 15:00"))
        self.assertEqual(r.pick("the next one").spec.trigger.at, L("2026-12-25 15:00"))
        self.assertIn("Fri 18 Dec", r.question)
        self.assertEqual(ok("next monday at 9am open x").ambiguous, [])  # Monday is already next week
        self.assertEqual(ok("on friday at 3pm open x").ambiguous, [])

    def test_numeric_date_order(self):
        r = ok("remind me on 3/4 to call")
        self.assertEqual(r.ambiguous, ["date_order"])
        self.assertEqual(r.spec.trigger.at, L("2027-04-03 09:00"))
        self.assertEqual(r.alternatives[1].spec.trigger.at, L("2027-03-04 09:00"))
        self.assertEqual(ok("remind me on 25/12 to call").ambiguous, [])

    def test_missing_request(self):
        for t, kind in [("in 10 minutes", Kind.TASK), ("remind me in 5 minutes", Kind.NOTIFY)]:
            r = ok(t)
            self.assertEqual(r.ambiguous, ["what"])
            self.assertTrue(r.question)
            self.assertEqual(r.spec.kind, kind)
            self.assertEqual(r.spec.request, "")
        r2 = ok("remind me in 5 minutes").with_request("check the oven")
        self.assertEqual(r2.ambiguous, [])
        self.assertEqual(r2.spec.request, "check the oven")
        self.assertEqual(r2.spec.name, "Check the oven")

    def test_this_and_that_need_an_action(self):
        for t in ["do this after 1 hour", "do that in 5 minutes", "do this or that after 1 hour", "run it in an hour"]:
            with self.subTest(t=t):
                r = ok(t)
                self.assertEqual(r.ambiguous, ["deictic"])
                self.assertTrue(r.needs_answer)

    def test_today_without_a_time_has_no_default(self):
        r = ok("remind me today to call")
        self.assertIsNone(r.spec)
        self.assertEqual(r.ambiguous, ["time_missing"])
        self.assertIn("What time", r.question)

    def test_several_times_and_clock_vs_delay(self):
        self.assertEqual(ok("at 9 and 5pm open mail").ambiguous, ["several_times"])
        self.assertEqual(ok("in 2 hours at 5pm open mail").ambiguous, ["time_clash"])

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_biweekly(self):
        r = ok("biweekly on friday at 4 send a report")
        self.assertEqual(r.ambiguous, ["biweekly"])
        self.assertIn("twice a week", r.question)

    def test_event_plus_time(self):
        r = ok("when my render finishes in 10 minutes shut down")
        self.assertEqual(r.ambiguous, ["event_plus_time"])
        self.assertEqual(r.spec.trigger.kind, "event")

    def test_assumptions_are_reported_not_asked(self):
        r = ok("remind me tomorrow to send the invoice")
        self.assertEqual(r.ambiguous, [])
        self.assertTrue(any("9:00" in a for a in r.assumptions))
        self.assertLess(r.spec.confidence, 1.0)
        self.assertEqual(ok("in 5 minutes open x").spec.confidence, 1.0)


class TestTimeMaths(unittest.TestCase):
    def test_bare_time_in_the_past_rolls_to_the_next_occurrence(self):
        now = datetime(2026, 12, 16, 9, 0, 20, tzinfo=ZoneInfo(TZ))
        r = ok("at 9am open mail", now)
        self.assertEqual(r.spec.trigger.at, L("2026-12-17 09:00"))
        r = ok("at 9 open mail", now)  # 9 pm today is nearer than 9 am tomorrow
        self.assertEqual(r.spec.trigger.at, L("2026-12-16 21:00"))

    def test_midnight_rollover(self):
        now = datetime(2026, 12, 16, 23, 50, tzinfo=ZoneInfo(TZ))
        self.assertEqual(ok("in 20 minutes lock the screen", now).spec.trigger.at, L("2026-12-17 00:10"))
        self.assertEqual(ok("at 12:05 am lock the screen", now).spec.trigger.at, L("2026-12-17 00:05"))
        self.assertEqual(ok("at midnight lock the screen", now).spec.trigger.at, L("2026-12-17 00:00"))
        self.assertEqual(ok("tomorrow at 12 am lock the screen", now).spec.trigger.at, L("2026-12-17 00:00"))

    def test_leap_day(self):
        now = datetime(2027, 12, 31, 10, 0, tzinfo=ZoneInfo(TZ))
        r = ok("on 29 february remind me to call", now)
        self.assertEqual(r.spec.trigger.at, L("2028-02-29 09:00"))
        self.assertEqual(ok("on 29 february 2028 at 5pm remind me to call", now).spec.trigger.at, L("2028-02-29 17:00"))
        with self.assertRaises(ValidationError):
            P.parse("on 29 february 2027 remind me to call", now=now, tz=TZ)

    def test_date_already_passed_this_year_goes_to_next_year(self):
        r = ok("on 10 december remind me to call")
        self.assertEqual(r.spec.trigger.at, L("2027-12-10 09:00"))
        self.assertTrue(any("next year" in a for a in r.assumptions))
        r = ok("on the 10th remind me to pay")
        self.assertEqual(r.spec.trigger.at, L("2027-01-10 09:00"))

    def test_relative_calendar_units(self):
        self.assertEqual(ok("in 2 months remind me to renew").spec.trigger.at, L("2027-02-16 14:30"))
        self.assertEqual(ok("in 1 week remind me to renew").spec.trigger.at, L("2026-12-23 14:30"))
        self.assertEqual(ok("in 3 days at 5pm remind me to renew").spec.trigger.at, L("2026-12-19 17:00"))
        now = datetime(2027, 1, 31, 10, 0, tzinfo=ZoneInfo(TZ))
        self.assertEqual(ok("in 1 month remind me to renew", now).spec.trigger.at, L("2027-02-28 10:00"))

    def test_spring_forward_gap_moves_to_the_first_valid_minute(self):
        now = datetime(2027, 3, 13, 22, 0, tzinfo=ZoneInfo(NY))
        r = ok("tomorrow at 2:30am open the editor", now, NY)
        self.assertEqual(r.spec.trigger.at, local_to_epoch(datetime(2027, 3, 14, 3, 0), ZoneInfo(NY)))
        self.assertEqual(datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo(NY)).strftime("%H:%M %Z"), "03:00 EDT")
        self.assertEqual(r.spec.tz, NY)
        self.assertIn("EDT", r.spec.human)

    def test_fall_back_fires_on_the_first_occurrence(self):
        now = datetime(2027, 11, 6, 22, 0, tzinfo=ZoneInfo(NY))
        r = ok("tomorrow at 1:30am open the editor", now, NY)
        d = datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo(NY))
        self.assertEqual((d.hour, d.minute, d.tzname()), (1, 30, "EDT"))

    def test_relative_hours_are_absolute_across_dst(self):
        now = datetime(2027, 3, 14, 0, 30, tzinfo=ZoneInfo(NY))
        r = ok("in 3 hours open the editor", now, NY)
        self.assertEqual(r.spec.trigger.at, now.timestamp() + 3 * 3600)
        d = datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo(NY))
        self.assertEqual((d.hour, d.minute), (4, 30))

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_31st_of_the_month_skips_short_months(self):
        now = datetime(2027, 1, 31, 10, 0, tzinfo=ZoneInfo(TZ))
        r = ok("every month on the 31st at 9am export invoices", now)
        t = r.spec.trigger
        self.assertEqual(t.rrule, "FREQ=MONTHLY;BYMONTHDAY=31;BYHOUR=9;BYMINUTE=0;BYSECOND=0")
        n1 = compute_next(t, TZ, now.timestamp())
        n2 = compute_next(t, TZ, n1)
        self.assertEqual(local_str(n1), "2027-03-31 09:00")
        self.assertEqual(local_str(n2), "2027-05-31 09:00")
        self.assertTrue(any("do not have that day" in a for a in r.assumptions))

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_last_day_of_month_hits_every_month(self):
        r = ok("on the last day of every month at 5pm close the books")
        t = r.spec.trigger
        seq, cur = [], NOW.timestamp()
        for _ in range(4):
            cur = compute_next(t, TZ, cur)
            seq.append(local_str(cur))
        self.assertEqual(seq, ["2026-12-31 17:00", "2027-01-31 17:00", "2027-02-28 17:00", "2027-03-31 17:00"])

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_leap_day_yearly(self):
        now = datetime(2027, 12, 31, 10, 0, tzinfo=ZoneInfo(TZ))
        r = ok("every year on 29 february at 9 do the backup", now)
        self.assertEqual(local_str(compute_next(r.spec.trigger, TZ, now.timestamp())), "2028-02-29 09:00")
        self.assertTrue(any("leap" in a for a in r.assumptions))

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_daily_at_a_gap_hour_still_fires_each_day(self):
        now = datetime(2027, 3, 13, 22, 0, tzinfo=ZoneInfo(NY))
        t = ok("every day at 2:30am open the editor", now, NY).spec.trigger
        a = compute_next(t, NY, now.timestamp())
        b = compute_next(t, NY, a)
        self.assertEqual(datetime.fromtimestamp(a, ZoneInfo(NY)).strftime("%m-%d %H:%M"), "03-14 03:00")
        self.assertEqual(datetime.fromtimestamp(b, ZoneInfo(NY)).strftime("%m-%d %H:%M"), "03-15 02:30")

    def test_other_zones(self):
        now = datetime(2026, 12, 16, 14, 30, tzinfo=ZoneInfo("Europe/London"))
        r = ok("tomorrow at 6pm remind me to call", now, "Europe/London")
        self.assertEqual(r.spec.trigger.at, L("2026-12-17 18:00", "Europe/London"))
        self.assertIn("GMT", r.spec.human)
        r = P.parse("tomorrow at 6pm remind me to call", now=now.timestamp(), tz=ZoneInfo("Asia/Tokyo"))
        self.assertEqual(r.spec.tz, "Asia/Tokyo")

    def test_now_as_epoch_and_default_tz(self):
        r = P.parse("in 10 minutes open x", now=NOW.timestamp(), tz=TZ)
        self.assertAlmostEqual(r.spec.trigger.at, NOW.timestamp() + 600, delta=0.5)
        with mock.patch.object(P, "system_tz_name", return_value="Europe/Paris"):
            self.assertEqual(P.parse("in 10 minutes open x", now=NOW.timestamp()).spec.tz, "Europe/Paris")

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_every_n_units_without_a_time_starts_one_period_out(self):
        r = ok("every 2 weeks open the reports folder")
        self.assertEqual(local_str(r.spec.trigger.dtstart), "2026-12-30 14:30")
        self.assertTrue(any("now" in a for a in r.assumptions))
        r = ok("every 3 days open the reports folder")
        self.assertEqual(local_str(r.spec.trigger.dtstart), "2026-12-19 14:30")

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_starting_condition(self):
        r = ok("every day from tomorrow at 9am open the log")
        self.assertEqual(local_str(r.spec.trigger.dtstart), "2026-12-17 09:00")
        r = ok("every monday at 9am starting next week open the log")
        self.assertEqual(local_str(r.spec.trigger.dtstart), "2026-12-21 09:00")

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_count_and_until_are_exclusive_and_valid(self):
        for t in ["every day at 9am 3 times open x", "every weekday at 9 until friday open x",
                  "every 2 hours until 6pm open x", "every day for 5 days at 8pm open x"]:
            with self.subTest(t=t):
                tr = ok(t).spec.trigger
                self.assertFalse(tr.count is not None and tr.until is not None)
                tr.validate()

    def test_sunset_and_sunrise(self):
        P.set_location(None)
        r = ok("remind me at sunset to close the shutters")
        self.assertTrue(any("estimated" in a for a in r.assumptions))
        d = datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo(TZ))
        self.assertEqual(d.date().isoformat(), "2026-12-16")
        self.assertLess(abs((d.hour * 60 + d.minute) - (17 * 60 + 27)), 8)  # Delhi, mid December
        r = ok("tomorrow at sunrise remind me to meditate")
        d = datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo(TZ))
        self.assertEqual(d.date().isoformat(), "2026-12-17")
        self.assertLess(abs((d.hour * 60 + d.minute) - (7 * 60 + 8)), 8)
        # explicit location beats the zone's default city; Reykjavik sunset in December is about 15:30 UTC
        P.set_location(64.15, -21.94)
        try:
            r = ok("at sunset remind me to x", tz="UTC", now=datetime(2026, 12, 16, 9, 0, tzinfo=ZoneInfo("UTC")))
            d = datetime.fromtimestamp(r.spec.trigger.at, ZoneInfo("UTC"))
            self.assertLess(abs((d.hour * 60 + d.minute) - (15 * 60 + 30)), 20)
            self.assertFalse(any("estimated" in a for a in r.assumptions))
        finally:
            P.set_location(None)

    def test_sunset_without_a_known_place_asks(self):
        P.set_location(None)
        r = P.parse("at sunset open the blinds", now=datetime(2026, 12, 16, 9, 0, tzinfo=ZoneInfo("Pacific/Auckland")),
                    tz="Pacific/Auckland")
        self.assertIsNone(r.spec)
        self.assertEqual(r.ambiguous, ["location"])

    def test_sunset_repeat_is_refused_plainly(self):
        with self.assertRaises(ValidationError):
            P.parse("every day at sunset open the blinds", now=NOW, tz=TZ)


class TestSplitAndHelpers(unittest.TestCase):
    def test_split_request_forms(self):
        cases = [
            ("in 20 minutes pause the music and lock the screen", ("in 20 minutes", "pause the music and lock the screen", "prefix")),
            ("pause the music in 20 minutes", ("in 20 minutes", "pause the music", "suffix")),
            ("every weekday at 9 open my work layout", ("every weekday at 9", "open my work layout", "prefix")),
            ("open my work layout every weekday at 9", ("every weekday at 9", "open my work layout", "suffix")),
            ("pause the music", ("", "pause the music", "none")),
            ("remind me to call mom tomorrow at 6pm", ("tomorrow at 6pm", "call mom", "suffix")),
            ("when my render finishes, shut down", ("when my render finishes", "shut down", "prefix")),
            ("kal subah 7 baje alarm laga do", ("kal subah 7 baje", "Alarm", "prefix")),
        ]
        for text, expect in cases:
            with self.subTest(text=text):
                self.assertEqual(P.split_request(text), expect)

    def test_split_request_with_the_phrase_in_the_middle(self):
        when, req, form = P.split_request("export the sequence tomorrow at 6pm and then shut down")
        self.assertEqual(when, "tomorrow at 6pm")
        self.assertEqual(form, "split")
        self.assertIn("export the sequence", req)

    def test_split_request_never_raises_on_impossible_dates(self):
        self.assertEqual(P.split_request("remind me yesterday to call")[0], "yesterday")
        self.assertEqual(P.split_request("on 30 february remind me to pay")[0], "on 30 february")

    def test_control_characters_are_ignored(self):
        r = ok("\x00\x01in 5 minutes\x00 open x")
        self.assertEqual(r.spec.request, "open x")

    def test_consumed_span_points_at_the_when_phrase(self):
        text = "please pause the music in 20 minutes thanks"
        r = ok(text)
        s, e = r.consumed
        self.assertEqual(text[s:e], "in 20 minutes")

    def test_strip_schedule(self):
        self.assertEqual(P.strip_schedule("in 20 minutes pause the music"), "pause the music")
        self.assertEqual(P.strip_schedule("pause the music"), "pause the music")
        self.assertEqual(P.strip_schedule("schedule this for tomorrow at 6pm open obs"), "open obs")
        self.assertEqual(P.strip_schedule(""), "")

    def test_parse_when_for_move_it(self):
        cases = [("10", "2026-12-16 22:00"), ("to 10", "2026-12-16 22:00"), ("to 10 am", "2026-12-17 10:00"),
                 ("tomorrow 6pm", "2026-12-17 18:00"), ("in an hour", "2026-12-16 15:30"),
                 ("to tomorrow at 9am", "2026-12-17 09:00"), ("at 11:15 pm", "2026-12-16 23:15"),
                 ("an hour later", "2026-12-16 15:30")]
        for text, expect in cases:
            with self.subTest(text=text):
                r = P.parse_when(text, now=NOW, tz=TZ)
                self.assertIsNotNone(r)
                self.assertEqual(r.ambiguous, [])
                self.assertAlmostEqual(r.spec.trigger.at, L(expect), delta=0.6)
        self.assertIsNone(P.parse_when("banana", now=NOW, tz=TZ))

    def test_clock_reference(self):
        self.assertEqual(P.parse_clock_ref("cancel the 9 am one"), (9, 0, "am"))
        self.assertEqual(P.parse_clock_ref("cancel the 18:30 job"), (18, 30, None))
        self.assertEqual(P.parse_clock_ref("move the 6:15pm reminder"), (6, 15, "pm"))
        self.assertEqual(P.parse_clock_ref("cancel the 9"), (9, 0, None))
        self.assertIsNone(P.parse_clock_ref("cancel the render one"))

    def test_next_fire_wraps_the_engine(self):
        t = Trigger(at=L("2026-12-17 09:00"))
        self.assertEqual(P.next_fire(t, TZ, NOW.timestamp()), L("2026-12-17 09:00"))
        self.assertIsNone(P.next_fire(t, TZ, L("2026-12-18 09:00")))
        self.assertIsNone(P.next_fire(Trigger(event={"type": "usb_plugged"}), TZ, NOW.timestamp()))
        self.assertEqual(P.next_fire(Trigger(interval_s=600, dtstart=NOW.timestamp() + 600), TZ, NOW.timestamp()),
                         NOW.timestamp() + 600)

    def test_names(self):
        self.assertEqual(ok("in 5 minutes pause the music").spec.name, "Pause the music")
        long = ok("in 5 minutes " + "export the sequence and then upload it to the shared drive for review")
        self.assertLessEqual(len(long.spec.name), 48)
        self.assertEqual(ok("in 5 minutes").spec.name, "Scheduled job")

    def test_language_tag(self):
        self.assertEqual(ok("kal subah 7 baje alarm laga do").lang, "hi")
        self.assertEqual(ok("tomorrow at 6pm open obs").lang, "en")


class TestDescribe(unittest.TestCase):
    def test_one_shot_echo_has_day_time_zone_and_once(self):
        h = ok("tomorrow at 6pm remind me and export the Premiere sequence").spec.human
        self.assertEqual(h, "Tomorrow, Thu 17 Dec, 6:00 pm IST, once. Say 'move it' to change.")
        h = ok("on 25 december at noon remind me to call").spec.human
        self.assertEqual(h, "Fri 25 Dec, 12:00 pm IST, once. Say 'move it' to change.")
        h = ok("in 20 minutes pause the music").spec.human
        self.assertTrue(h.startswith("In 20 minutes: Today, Wed 16 Dec, 2:50 pm IST, once."))
        h = ok("on 15 march 2027 at 10am remind me to file").spec.human
        self.assertIn("Mon 15 Mar 2027", h)

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_recurring_echo(self):
        self.assertEqual(ok("every weekday at 9 open my work layout").spec.human,
                         "Every weekday at 9:00 am IST. Next: Tomorrow, Thu 17 Dec, 9:00 am IST. Say 'move it' to change.")
        self.assertIn("Every other Tuesday at 10:00 am IST", ok("every other tuesday at 10am run x").spec.human)
        self.assertIn("On the first Monday of every month", ok("every first monday at 9am open x").spec.human)
        self.assertIn("Every 15 minutes", ok("every 15 minutes check x").spec.human)
        self.assertIn("3 times", ok("every day at 9am 3 times open x").spec.human)
        self.assertIn("until Fri 18 Dec", ok("every weekday at 9 until friday open x").spec.human)

    def test_event_echo(self):
        self.assertEqual(ok("when my render finishes, shut down").spec.human,
                         "When your render finishes, once. Say 'cancel it' to remove.")
        self.assertIn("every time", ok("whenever I plug in a USB open the backup folder").spec.human)

    def test_describe_accepts_a_bare_trigger(self):
        t = Trigger(at=L("2026-12-17 09:00"))
        self.assertIn("Tomorrow, Thu 17 Dec, 9:00 am", P.describe(t, NOW))


@unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
class TestCron(unittest.TestCase):
    def test_conversions(self):
        cases = {
            "*/15 * * * *": "FREQ=HOURLY;BYMINUTE=0,15,30,45;BYSECOND=0",
            "0 9 * * 1-5": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0;BYSECOND=0",
            "30 18 1 * *": "FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=18;BYMINUTE=30;BYSECOND=0",
            "0 0 25 12 *": "FREQ=YEARLY;BYMONTH=12;BYMONTHDAY=25;BYHOUR=0;BYMINUTE=0;BYSECOND=0",
            "@weekly": "FREQ=WEEKLY;BYDAY=SU;BYHOUR=0;BYMINUTE=0;BYSECOND=0",
            "@daily": "FREQ=DAILY;BYHOUR=0;BYMINUTE=0;BYSECOND=0",
            "@hourly": "FREQ=HOURLY;BYMINUTE=0;BYSECOND=0",
            "0 8,20 * * *": "FREQ=DAILY;BYHOUR=8,20;BYMINUTE=0;BYSECOND=0",
            "0 7 * * mon,wed,fri": "FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=7;BYMINUTE=0;BYSECOND=0",
            "0 0 * * 7": "FREQ=WEEKLY;BYDAY=SU;BYHOUR=0;BYMINUTE=0;BYSECOND=0",
            "* * * * *": "FREQ=MINUTELY;BYSECOND=0",
        }
        for expr, rule in cases.items():
            with self.subTest(expr=expr):
                self.assertEqual(P.cron_to_rrule(expr), rule)
                t = Trigger(rrule=P.cron_to_rrule(expr))
                t.validate()
                self.assertIsNotNone(compute_next(t, TZ, NOW.timestamp()))

    def test_next_fire_matches_cron_meaning(self):
        t = Trigger(rrule=P.cron_to_rrule("0 9 * * 1-5"))
        self.assertEqual(local_str(compute_next(t, TZ, NOW.timestamp())), "2026-12-17 09:00")
        t = Trigger(rrule=P.cron_to_rrule("*/15 * * * *"))
        self.assertEqual(local_str(compute_next(t, TZ, NOW.timestamp())), "2026-12-16 14:45")

    def test_unsupported_and_bad(self):
        for bad in ["0 9 1 * 1", "0 9 * *", "61 * * * *", "0 25 * * *", "a b c d e", "*/0 * * * *"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    P.cron_to_rrule(bad)


class TestModelJson(unittest.TestCase):
    def v(self, d):
        return P.validate_spec_json(d, NOW, TZ)

    def test_phrase_iso_and_epoch_times(self):
        self.assertEqual(self.v({"when": "in 20 minutes", "task": "pause the music"}).trigger.at, NOW.timestamp() + 1200)
        self.assertEqual(self.v({"when": "2026-12-17T09:00", "task": "open x"}).trigger.at, L("2026-12-17 09:00"))
        self.assertEqual(self.v({"when": "2026-12-17T09:00:00+05:30", "task": "open x"}).trigger.at, L("2026-12-17 09:00"))
        self.assertEqual(self.v({"when": "2026-12-17T03:30:00Z", "task": "open x"}).trigger.at, L("2026-12-17 09:00"))
        self.assertEqual(self.v({"when": L("2026-12-17 09:00"), "task": "open x"}).trigger.at, L("2026-12-17 09:00"))
        self.assertEqual(self.v({"when": "tomorrow at 6pm", "task": "open x"}).trigger.at, L("2026-12-17 18:00"))

    def test_task_is_cleaned_and_defaults(self):
        sp = self.v({"when": "2026-12-17T09:00", "task": "in 5 minutes pause the music", "kind": "notify", "grace_s": 600})
        self.assertEqual(sp.request, "pause the music")
        self.assertEqual(sp.kind, Kind.NOTIFY)
        self.assertEqual(sp.grace_s, 600)
        self.assertEqual(sp.tz, TZ)
        self.assertEqual(sp.name, "Pause the music")
        self.assertTrue(sp.human)
        sp = self.v({"when": "2026-12-17T09:00", "request": "open x", "name": "My name"})
        self.assertEqual((sp.name, sp.kind), ("My name", Kind.TASK))

    @unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
    def test_rrule_interval_and_event(self):
        sp = self.v({"rrule": "FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0", "task": "open the layout"})
        self.assertEqual(local_str(sp.trigger.dtstart), "2026-12-21 09:00")
        sp = self.v({"rrule": "RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "task": "open x", "count": 3})
        self.assertEqual(sp.trigger.count, 3)
        sp = self.v({"interval_s": 600, "task": "check x"})
        self.assertEqual(sp.trigger.interval_s, 600)
        sp = self.v({"event": {"type": "app_opened", "match": {"name": "Premiere"}}, "task": "set the layout"})
        self.assertEqual((sp.trigger.event["type"], sp.trigger.event["once"]), ("app_opened", True))

    def test_rejects_unvalidated_model_output(self):
        bad = [
            {"when": "2026-12-16T14:00:00", "task": "x"},  # past
            {"when": "2026-12-17T09:00"},  # no task
            {"when": "2026-12-17T09:00", "task": "in 5 minutes"},  # nothing left to run
            {"when": "banana", "task": "x"},
            {"task": "x"},  # no time at all
            {"when": "2026-12-17T09:00", "task": "x", "kind": "bogus"},
            {"when": "2026-12-17T09:00", "task": "x", "until": "2026-12-20T09:00"},
            {"when": "2026-12-17T09:00", "task": "x", "count": 2},
            {"interval_s": 30, "task": "x"},
            {"rrule": "FREQ=DAILY", "interval_s": 600, "task": "x"},
            {"rrule": "FREQ=DAILY;COUNT=2;UNTIL=20271231T000000", "task": "x"},
            {"rrule": "FREQ=DAILY;COUNT=2", "until": "2027-12-31T00:00", "task": "x"},
            {"rrule": "FREQ=MINUTELY;INTERVAL=0", "task": "x"},
            {"rrule": "FREQ=SECONDLY", "task": "x"},
            {"rrule": "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30", "task": "x"},
            {"rrule": "BYDAY=MO", "task": "x"},
            {"rrule": "not a rule", "task": "x"},
            {"event": {"match": {}}, "task": "x"},
            {"when": "2040-01-01T09:00", "task": "x"},
            "not a dict",
            None,
        ]
        for d in bad:
            with self.subTest(d=d):
                with self.assertRaises(ValidationError):
                    self.v(d)

    def test_event_cannot_combine_with_repeat(self):
        with self.assertRaises(ValidationError):
            self.v({"event": {"type": "usb_plugged"}, "interval_s": 600, "task": "x"})


class TestFallback(unittest.TestCase):
    def test_dateparser_is_optional_and_marked_uncertain(self):
        phrase = "remind me about the party the week after next"
        with mock.patch.dict(sys.modules, {"dateparser": None, "dateparser.search": None}):
            self.assertIsNone(P.parse(phrase, now=NOW, tz=TZ))
        fake_search = types.ModuleType("dateparser.search")
        seen = {}

        def search_dates(text, languages=None, settings=None):
            seen.update(languages=languages, settings=settings)
            return [("the week after next", datetime(2026, 12, 25, 9, 0, tzinfo=ZoneInfo(TZ)))]

        fake_search.search_dates = search_dates
        fake = types.ModuleType("dateparser")
        fake.search = fake_search
        with mock.patch.dict(sys.modules, {"dateparser": fake, "dateparser.search": fake_search}):
            r = P.parse(phrase, now=NOW, tz=TZ)
        self.assertIsNotNone(r)
        self.assertEqual(r.spec.confidence, 0.6)
        self.assertEqual(r.spec.trigger.at, L("2026-12-25 09:00"))
        self.assertEqual(r.spec.request, "the party")
        self.assertEqual(r.spec.kind, Kind.NOTIFY)
        self.assertIn("please confirm", r.assumptions[0])
        self.assertEqual(seen["languages"], ["en", "hi"])
        self.assertEqual(seen["settings"]["PREFER_DATES_FROM"], "future")
        self.assertEqual(seen["settings"]["TIMEZONE"], TZ)

    def test_fallback_ignores_text_without_a_time_word(self):
        fake_search = types.ModuleType("dateparser.search")
        fake_search.search_dates = lambda *a, **k: [("x", NOW)]
        fake = types.ModuleType("dateparser")
        fake.search = fake_search
        with mock.patch.dict(sys.modules, {"dateparser": fake, "dateparser.search": fake_search}):
            self.assertIsNone(P.parse("open the pod bay doors", now=NOW, tz=TZ))


if __name__ == "__main__":
    unittest.main()
