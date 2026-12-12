import pytest

from test_dashboard_help_map import demo_page  # noqa: F401


REPLAY_ANIMATIONS = """(async () => {
  const bar = document.getElementById('replayBar');
  const animations = [...bar.querySelectorAll('.rb-rec,.rb-flicker')]
    .flatMap(element => element.getAnimations());
  await Promise.all(animations.map(animation => animation.ready));
  const times = animations.map(animation => animation.currentTime);
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  return {
    hidden: bar.getAttribute('aria-hidden'),
    animations: Object.fromEntries(animations.map((animation, i) => [
      animation.animationName,
      [animation.playState, animation.currentTime > times[i]],
    ])),
  };
})()"""


@pytest.mark.parametrize('motion', ['no-preference', 'reduce'])
def test_replay_bar_animations_run_only_while_open(demo_page, motion):
    client, evaluate, _size, open_page = demo_page
    client.call('Emulation.setEmulatedMedia', features=[{'name': 'prefers-reduced-motion', 'value': motion}])
    open_page()
    assert evaluate(f"matchMedia('(prefers-reduced-motion: {motion})').matches")

    initially_closed = evaluate(REPLAY_ANIMATIONS)
    evaluate('startReplay([...gmap.keys()].slice(0, 1))')
    opened = evaluate(REPLAY_ANIMATIONS)
    evaluate("document.getElementById('rbClose').click()")
    closed_again = evaluate(REPLAY_ANIMATIONS)

    names = ('rb-rec-blink', 'rb-flicker')
    paused = {name: ['paused', False] for name in names}
    running = {name: ['running', True] for name in names}
    assert initially_closed == closed_again == {'hidden': 'true', 'animations': paused}
    assert opened == {'hidden': 'false', 'animations': running}
