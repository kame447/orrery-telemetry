import contextlib, io, json, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from bin.lib import cutover_wrapper as cw

class Controller:
    def __init__(self): self.events=[]
    def list_services(self, home, plan): return [cw.ManagedService("dashboard","systemd-user","fixture.service")]
    def stop_service(self, home, service): self.events.append("stop")
    def start_service(self, home, service): self.events.append("start")
    def wait_mail_ready(self, home, url): pass

class NoopEvidence(unittest.TestCase):
    def test_cases(self):
        cases = [
            ("valid",0,"ALREADY_INSTANCE","",True,"unchanged",True),
            ("project descriptor",0,"ALREADY_INSTANCE","",False,"unchanged",False),
            ("nonzero json",2,'{"status":"ALREADY_INSTANCE"}',"",True,"unchanged",False),
            ("json not official",0,'{"status":"ALREADY_INSTANCE"}',"",True,"unchanged",False),
            ("stderr warning",0,"ALREADY_INSTANCE","unexpected",True,"unchanged",False),
            ("new committed",0,"ALREADY_INSTANCE","",True,"new",False),
            ("new publishing",0,"ALREADY_INSTANCE","",True,"publishing",False),
            ("unknown record",0,"ALREADY_INSTANCE","",True,"invalid",False),
            ("old record changed",0,"ALREADY_INSTANCE","",True,"changed",False),
            ("previous publishing",0,"ALREADY_INSTANCE","",True,"previous",False),
        ]
        for name,rc,out,err,instance,change,ok in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as root:
                home=Path(root).resolve()
                (home/"connections").mkdir()
                descriptor={"scope_mode":"instance","canonical_project_key":"/project","legacy_project_keys":["/other"],"expected_server_instance_id":"instance-1"} if instance else {"scope_mode":"project"}
                (home/"connections/local.json").write_text(json.dumps(descriptor))
                def record(key, phase):
                    p=home/cw.BACKUPS_REL/key
                    p.mkdir(parents=True,exist_ok=True)
                    (p/"manifest.json").write_text(json.dumps({"schema_version":1,"home":str(home),"phase":phase}))
                if change=="changed": record("run-old","committed")
                if change=="previous": record("run-old","publishing")
                ctrl=Controller()
                def runner(cli,args):
                    if args[0]=="plan":
                        return subprocess.CompletedProcess(args,0,json.dumps({"cutover":{"result":"ready","reason":"MANAGED_PROJECT_SCOPE","exit_code":0},"writers":[]}),"")
                    if change=="new": record("run-new","committed")
                    if change=="publishing": record("run-new","publishing")
                    if change=="invalid": (home/cw.BACKUPS_REL/"run-incomplete").mkdir(parents=True)
                    if change=="changed": record("run-old","rolled-back")
                    return subprocess.CompletedProcess(args,rc,out,err)
                with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
                    result=cw.cmd_run(home,json_output=True,controller=ctrl,cli_runner=runner)
                self.assertEqual(result,0 if ok else cw.EXIT_UNKNOWN)
                self.assertEqual("start" in ctrl.events,ok)
                self.assertEqual((home/cw.SENTINEL_REL).exists(),not ok)
                if not ok:
                    self.assertEqual(json.loads((home/cw.SENTINEL_REL).read_text())["phase"],"recovery_required")
                    payload=json.loads(output.getvalue())
                    self.assertEqual(payload.get("rollback_command"),"")
                    self.assertEqual(payload.get("recovery_steps"),[])
