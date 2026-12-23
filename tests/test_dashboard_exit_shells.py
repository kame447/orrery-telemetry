"""The panel and bulk Exit ask first only when background shells are certainly running (#470)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = (Path(__file__).resolve().parents[1] / 'dashboard/index.html').read_text()


def function(name):
    return re.search(r'(?:async )?function ' + name + r'\(.*?\n}', SOURCE, re.S).group()


def run(js):
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    helpers = ''.join(function(name) + '\n' for name in
                      ('shellCount', 'shellsText'))
    result = subprocess.run(['node', '-e', "const toasts=[];const toast=(t,m)=>toasts.push(m);" + helpers + js],
                            text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


PANEL = """
  let lastData=[],panelName='Pilot',state={a:{background_shells:%s}},sent=0;
  const panelAgentState=()=>state,exitPanelAgent=()=>{sent++},refreshPanelButtons=()=>{};
  const button={textContent:'Exit',classList:{add(){},remove(){}}},TM=()=>button;
  const ARM_MS=5000,setTimeout=()=>1,clearTimeout=()=>{};
  let panelExitArmed='',panelExitTimer=0;
"""


@pytest.mark.parametrize('shells,first', [(1, 0), (0, 1), (None, 1)])
def test_panel_exit_needs_a_second_press_only_while_shells_run(shells, first):
    js = PANEL % json.dumps(shells) + function('showPanelExitArm') + function('pressPanelExit')
    js += "pressPanelExit();const a=[sent,button.textContent];"
    js += "if(!sent)pressPanelExit();console.log(JSON.stringify([a,sent,toasts]));"
    armed, sent, toasts = run(js)
    assert sent == 1
    assert armed == [first, 'Exit' if first else '1 running · Exit?']
    assert toasts == ([] if first else ['> Pilot  ::  1 background shell is running. Press again to exit'])


def test_bulk_exit_names_the_agents_with_running_shells():
    js = """
      let lastData=[],bulkArm=null,bulkArmTimer=null;const ARM_MS=5000,setTimeout=()=>1,clearTimeout=()=>{};
      const text={textContent:''},button={classList:{toggle(){}},querySelector:()=>text};
      const document={getElementById:()=>button},_clearBulkArm=()=>{};
      const gmap=new Map([['A',{backgroundShells:2}],['B',{backgroundShells:0}],['C',{backgroundShells:null}]]);
      const selCategorize=()=>({exitable:['A','B','C'],resumable:[]});
    """
    js += function('busyShells') + "let bulkWarned='';" + function('_armBulk') + "_armBulk('exit');console.log(JSON.stringify([text.textContent,toasts]));"
    assert run(js) == ['Confirm Exit 3',
                       ['> background shells running: A (2). Press again to exit']]


def test_bulk_exit_asks_again_when_new_shells_appear_before_the_second_press():
    js = """
      let lastData=[],bulkArm=null,bulkArmTimer=null,bulkBusy=false,bulkWarned='';
      const ARM_MS=5000,setTimeout=()=>1,clearTimeout=()=>{},sent=[];
      const text={textContent:''},button={classList:{toggle(){}},querySelector:()=>text};
      const document={getElementById:()=>button},_clearBulkArm=()=>{bulkArm=null};
      const gmap=new Map([['West',{backgroundShells:0}],['North',{backgroundShells:2}]]);
      let picked=['West'];const selCategorize=()=>({exitable:picked,resumable:[]});
      const bulkDispatch=async(kind,names)=>sent.push(names);
    """
    js += function('busyShells') + function('_armBulk') + function('bulkExit')
    js += """(async()=>{await bulkExit();picked=['West','North'];await bulkExit();const early=sent.length;
      await bulkExit();console.log(JSON.stringify([early,sent,toasts]));})();"""
    assert run(js) == [0, [['West', 'North']],
                       ['> background shells running: North (2). Press again to exit']]


def test_closing_or_switching_the_panel_drops_the_first_press():
    js = PANEL % 2 + function('showPanelExitArm') + function('disarmPanelExit') + function('pressPanelExit')
    js += "pressPanelExit();disarmPanelExit();pressPanelExit();console.log(JSON.stringify(sent));"
    assert run(js) == 0
    assert "if(name!==panelName&&typeof disarmPanelExit==='function')disarmPanelExit();" in SOURCE
