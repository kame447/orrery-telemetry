"""The panel and bulk Exit ask first only when background shells are certainly running (#470)."""
import json
import os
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


GUARDS = '\n'.join(line for line in SOURCE.splitlines()
                   if line.startswith(('function pressedTooSoon(', 'function ignoreHeldEnter(')))
PANEL_LISTENERS = SOURCE[SOURCE.index("TM('tm-exit-btn').addEventListener('keydown'"):]
PANEL_LISTENERS = PANEL_LISTENERS[:PANEL_LISTENERS.index('\n});') + 4]
BULK_LISTENERS = SOURCE[SOURCE.index("  if(eBtn){\n    eBtn.addEventListener('keydown'"):]
BULK_LISTENERS = BULK_LISTENERS[:BULK_LISTENERS.index('\n  }') + 4]


@pytest.mark.parametrize('listeners,armed', [(PANEL_LISTENERS, "panelExitArmed='Pilot'"), (BULK_LISTENERS, "bulkArm='exit'")])
def test_only_a_new_and_unhurried_press_answers_the_question(listeners, armed):
    js = """
      let sent=0,panelName='Pilot',panelExitArmed='',bulkArm=null;const panelExitArmedAt=1000,bulkArmedAt=1000,on={};
      const eBtn={addEventListener:(type,fn)=>{on[type]=fn}},TM=()=>eBtn,pressPanelExit=()=>{sent++},bulkExit=pressPanelExit;
    """ + GUARDS + '\n' + listeners + """
      const press=(detail,timeStamp)=>{const before=sent;on.click({detail,timeStamp});return sent-before};
      const first=press(1,1000);""" + armed + """;
      let stopped=0;const key=(name,repeat)=>on.keydown({key:name,repeat,preventDefault(){stopped++}});
      key('Enter',false);key('Tab',true);const kept=stopped;key('Enter',true);
      console.log(JSON.stringify([first,press(2,1100),press(1,1499),press(2,1600),press(1,1500),press(0,1500),kept,stopped]));
    """
    assert run(js) == [1, 0, 0, 0, 1, 1, 0, 1]


@pytest.fixture
def exit_page():
    """Real double clicks and key repeats, in an already running browser only."""
    endpoint = os.environ.get('ORRERY_TEST_CDP_URL')
    if not endpoint:
        pytest.skip('ORRERY_TEST_CDP_URL not set')
    sync_api = pytest.importorskip('playwright.sync_api')
    with sync_api.sync_playwright() as playwright:
        context = playwright.chromium.connect_over_cdp(endpoint).new_context()
        page = context.new_page()
        page.set_content('<button id="tm-exit-btn">Exit</button>'
                         '<button id="selbarExit"><span class="sb-tx">Exit</span></button>'
                         '<button id="selbarResume"><span class="sb-tx">Resume</span></button>')
        functions = ('shellCount', 'shellsText', 'busyShells', '_clearBulkArm', '_armBulk', 'bulkExit',
                     'showPanelExitArm', 'pressPanelExit')
        page.add_script_tag(content="""
          var sent=[],panelName='Pilot',bulkBusy=false,bulkArm=null,bulkArmTimer=null,bulkWarned='',bulkArmedAt=0;
          var panelExitArmed='',panelExitTimer=0,panelExitArmedAt=0;const ARM_MS=5000,toast=()=>{};
          const TM=id=>document.getElementById(id),gmap=new Map([['Pilot',{backgroundShells:1}]]);
          const panelAgentState=()=>({a:{background_shells:1}}),refreshPanelButtons=()=>{},updateSelBar=()=>{};
          const selCategorize=()=>({exitable:['Pilot'],resumable:[]});
          const exitPanelAgent=()=>sent.push('panel'),bulkDispatch=async()=>{sent.push('bulk')};
          const eBtn=TM('selbarExit');
        """ + '\n'.join([*map(function, functions), GUARDS, PANEL_LISTENERS, BULK_LISTENERS]))
        yield page
        context.close()


EXITS = pytest.mark.parametrize('button,kind', [('#tm-exit-btn', 'panel'), ('#selbarExit', 'bulk')])


@EXITS
def test_a_double_click_only_asks_and_a_later_press_exits(exit_page, button, kind):
    exit_page.dblclick(button)
    assert exit_page.evaluate('[sent,panelExitArmed||bulkArm]') == [[], 'Pilot' if kind == 'panel' else 'exit']
    exit_page.wait_for_timeout(600)
    exit_page.click(button)
    assert exit_page.evaluate('sent') == [kind]


@EXITS
def test_a_held_enter_never_exits_but_a_new_press_does(exit_page, button, kind):
    exit_page.focus(button)
    exit_page.keyboard.down('Enter')
    for _ in range(8):  # the first repeat comes after the half second
        exit_page.wait_for_timeout(150)
        exit_page.keyboard.down('Enter')
    exit_page.keyboard.up('Enter')
    assert exit_page.evaluate('sent') == []
    exit_page.keyboard.press('Enter')
    assert exit_page.evaluate('sent') == [kind]
