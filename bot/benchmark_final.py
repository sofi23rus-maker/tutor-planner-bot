"""Final-version measurements: synthetic SQLite, no token/config/real data."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import asyncio,csv,hashlib,json,tempfile
from datetime import datetime,timezone
from bot import benchmark as base

async def extended_size(folder,count,repeats,warmups,batches):
    rows=await base.run_size(folder,count,repeats,warmups,batches)
    raw=base.LessonStorage(folder/'synthetic.sqlite3')
    repository=base.PrivacyRepository(raw,base.DeletionLedger(folder/'synthetic-deletions.sqlite3'))
    repository.initialize()
    service=base.LessonService(repository,clock=lambda:base.CLOCK)
    expected=repository.list_lessons(101)
    for label,page in [('first',0),('middle',(count//5)//2),('last',(count-1)//5)]:
        def verify(value,page=page):
            base.ensure(value==dict(lessons=expected[page*5:page*5+5],total=count,
                page=page,pages=(count+4)//5),'Page content/count/owner/order mismatch')
        rows.append(await base.measure('page_'+label,count,
            lambda _,page=page:service.lesson_page(101,page),verify,repeats,warmups))
    original=repository.get_lesson(101,1)
    for field,values in [('student',('Synthetic A','Synthetic B')),
                         ('subject',('Subject A','Subject B')),('duration',(30,60))]:
        async def edit(index,field=field,values=values):
            nonlocal original
            proposed=dict(original,**{field:values[index%2]})
            number=await service.edit_lesson(101,original,field,values[index%2],
                                           f'final-benchmark-{field}-{index}')
            original=proposed
            return number
        def verify_edit(number):
            base.ensure(number==1 and repository.get_lesson(101,1)==original,
                        'Edit changed ID, fields or result unexpectedly')
        rows.append(await base.measure('edit_'+field,count,edit,verify_edit,repeats,warmups))
    for owner in base.OWNERS:
        actual=repository.list_lessons(owner)
        source=base.records(count)[(owner-101)*count:(owner-100)*count]
        if owner==101:source=[original if x['id']==1 else x for x in source]
        source.sort(key=lambda x:(x['date'],x['time'],x['id']))
        base.ensure(actual==source,'Final owner contents mismatch')
    with raw._connection() as db:
        base.ensure(db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','Integrity failed')
        base.ensure(db.execute('SELECT count(*) FROM lessons').fetchone()[0]==10*count,
                    'Final count mismatch')
    return rows

async def main():
    stamp=datetime.now(timezone.utc)
    destination=ROOT/'project_materials'/'performance'/stamp.strftime('final-%Y%m%d-%H%M%S-%f-UTC')
    destination.mkdir(parents=True,exist_ok=False)
    env=base.metadata(ROOT)
    env['measurement_script_sha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    env['measurement_script']='bot/benchmark_final.py'
    env['version_note']='Commit identifies the base revision; SHA-256 values identify the measured source files and script.'
    env['timestamp_utc']=stamp.isoformat()
    report=dict(environment=env,conditions=dict(sizes=[10,100,1000,10000],owners=10,
        repeats=21,warmups=3,measured_parallel_batches=5,concurrent_requests=10,
        page_size=5,page_positions=['first','middle','last'],edit_fields=['student','subject','duration'],
        telegram=False,deletion_events=0,clock=base.CLOCK.isoformat(),
        lessons_per_day=5,lesson_duration_minutes=60,selected_date=base.DAY.isoformat(),
        free_window='09:00-19:00',requested_duration_minutes=30,
        timing='Service and repository, including asyncio.to_thread; result validation outside individual timer',
        exclusions=['Telegram/network','handlers and formatting','backups','long-duration load'],
        p95_method='nearest rank',parallel_batch_includes_validation=True),results=[])
    for count in report['conditions']['sizes']:
        with tempfile.TemporaryDirectory(prefix='synthetic-',dir=destination) as folder:
            folder=Path(folder).resolve()
            base.ensure(folder.is_relative_to(destination.resolve()),'Unsafe temporary path')
            report['results'].extend(await extended_size(folder,count,21,3,5))
        (destination/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(f'Completed {count} per owner; all results and contents verified',flush=True)
    report['completed']=True
    (destination/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    columns=['operation','lessons_per_owner','total_lessons','samples','median_ms','p95_ms','min_ms','max_ms']
    with (destination/'results.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore');writer.writeheader();writer.writerows(report['results'])
    with (destination/'samples.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.writer(f)
        writer.writerow(['operation','lessons_per_owner','sample_number','elapsed_ms'])
        for row in report['results']:
            for index,value in enumerate(row['samples_ms'],1):
                writer.writerow([row['operation'],row['lessons_per_owner'],index,value])
    print(destination,flush=True)

if __name__=='__main__':asyncio.run(main())
