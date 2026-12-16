"""Register every slash command on a real discord.py CommandTree.

The lightweight Tree stub used by other tests does not enforce Discord's limits; this
test does, so an invalid description, option type or choice fails here instead of
crashing the bot at startup.
"""
from types import SimpleNamespace

import discord
from discord import app_commands

from football_hunter.catalog import all_command_names
from football_hunter.discord_bot import register_commands
from football_hunter.intel_commands import register_intel_commands
from football_hunter.match_search import register_match_search
from football_hunter.ucl_cards import register_ucl_command


async def test_all_commands_register_on_a_real_command_tree():
    client = discord.Client(intents=discord.Intents.default())
    tree = app_commands.CommandTree(client)
    bot = SimpleNamespace(tree=tree, providers=[], odds_providers=[], last_window_sync={})
    for register in (register_commands, register_intel_commands, register_match_search, register_ucl_command):
        register(bot)
    commands = tree.get_commands()
    assert len(commands) <= 100  # Discord's global slash-command limit
    assert sorted(c.name for c in commands) == sorted(all_command_names())
    for payload in (c.to_dict(tree) for c in commands):
        assert 1 <= len(payload["description"]) <= 100, payload["name"]
        for option in payload.get("options", []):
            assert len(option["description"]) <= 100, (payload["name"], option["name"])
            assert len(option.get("choices") or []) <= 25
