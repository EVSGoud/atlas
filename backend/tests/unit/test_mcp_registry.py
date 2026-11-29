"""Turning official MCP Registry entries (server.json) into commands Atlas can show the person and run."""
from atlas.infra.adapters.mcp_local import check_command
from atlas.integrations.mcp_registry import build_command, environment, offer, rank, suggested_app

FILESYSTEM = {   # the reference filesystem server, as the registry lists it
    "name": "io.github.modelcontextprotocol/server-filesystem", "version": "2.4.1",
    "description": "Secure file operations", "repository": {"url": "https://github.com/modelcontextprotocol/servers"},
    "packages": [{"registryType": "npm", "identifier": "@modelcontextprotocol/server-filesystem", "version": "2.4.1",
                  "transport": {"type": "stdio"},
                  "packageArguments": [{"type": "positional", "valueHint": "allowed_directory", "isRequired": True,
                                        "description": "A folder the server may use"}]}]}
FETCH = {"registryType": "pypi", "identifier": "mcp-server-fetch", "version": "2025.4.7", "transport": {"type": "stdio"}}
NAMED = {"registryType": "npm", "identifier": "@j0hanz/filesystem-mcp", "version": "2.23.0", "transport": {"type": "stdio"},
         "runtimeArguments": [{"type": "positional", "value": "-y"}],
         "packageArguments": [{"type": "named", "name": "--read-only"},                    # optional flag: left off
                              {"type": "named", "name": "--root", "value": "{dir}",
                               "variables": {"dir": {"description": "The folder to share"}}}],
         "environmentVariables": [{"name": "API_KEY", "isRequired": True, "isSecret": True},
                                  {"name": "MODE", "value": "fast"}]}
IMAGE = {"registryType": "oci", "identifier": "ghcr.io/acme/notes-mcp", "version": "1.2.0", "transport": {"type": "stdio"},
         "environmentVariables": [{"name": "NOTES_TOKEN", "isRequired": True, "isSecret": True}]}


def test_a_package_runs_at_its_exact_version_and_asks_for_what_it_leaves_open():
    command, needs = build_command(FILESYSTEM["packages"][0], {})
    assert command == ["npx", "-y", "@modelcontextprotocol/server-filesystem@2.4.1", "<allowed_directory>"]
    assert needs == [{"key": "arg:0", "label": "A folder the server may use", "hint": "allowed_directory",
                      "format": "string", "required": True}]
    command, needs = build_command(FILESYSTEM["packages"][0], {"arg:0": "C:/Users/me/Documents"})
    assert command[-1] == "C:/Users/me/Documents" and needs == []
    check_command(command)                                      # and it's a command Atlas is willing to run


def test_an_unfilled_command_cant_run():
    command, _ = build_command(FILESYSTEM["packages"][0], {})
    try:
        check_command(command)
    except ValueError:
        return
    raise AssertionError("a command with a <placeholder> left in it must not run")


def test_python_packages_run_with_uvx():
    assert build_command(FETCH, {}) == (["uvx", "mcp-server-fetch==2025.4.7"], [])


def test_named_arguments_and_their_variables():
    command, needs = build_command(NAMED, {})
    assert command == ["npx", "-y", "@j0hanz/filesystem-mcp@2.23.0", "--root=<dir>"]
    assert [n["key"] for n in needs] == ["arg:1.dir"]
    command, needs = build_command(NAMED, {"arg:1.dir": "D:/shared"})
    assert command[-1] == "--root=D:/shared" and not needs


def test_environment_takes_fixed_values_from_the_entry_and_the_rest_from_the_person():
    assert environment(NAMED, {}) == ({"MODE": "fast"}, ["API_KEY"])
    assert environment(NAMED, {"API_KEY": "k-123"}) == ({"MODE": "fast", "API_KEY": "k-123"}, [])


def test_a_container_image_gets_its_variables_passed_through_by_name():
    command, _ = build_command(IMAGE, {})
    assert command == ["docker", "run", "-i", "--rm", "-e", "NOTES_TOKEN", "ghcr.io/acme/notes-mcp:1.2.0"]
    assert "k-" not in " ".join(command)                        # the value goes in the environment, never the command


def test_an_offer_shows_who_published_it_and_which_ways_work_here():
    o = offer({**FILESYSTEM, "remotes": [{"type": "sse", "url": "https://x.example/sse"},
                                         {"type": "streamable-http", "url": "https://x.example/mcp"},
                                         {"type": "streamable-http", "url": "https://{tenant}.example/mcp"}],
               "packages": FILESYSTEM["packages"] + [{"registryType": "nuget", "identifier": "X", "version": "1",
                                                      "transport": {"type": "stdio"}}]})
    assert o["publisher"] == "io.github.modelcontextprotocol" and o["repository"].endswith("/servers")
    ways = {x["id"]: x.get("why_not") for x in o["options"]}
    assert "SSE" in ways["remote:0"] and ways["remote:1"] is None and "fill in" in ways["remote:2"]
    assert ways["package:0"] is None and ".NET" in ways["package:1"]
    assert o["options"][3]["inputs"][0]["hint"] == "allowed_directory"


def test_the_reference_server_and_close_names_come_first():
    def o(name, repo=True):
        return offer({"name": name, "version": "1", "repository": {"url": "https://g/x"} if repo else {},
                      "packages": [FETCH]})
    shuffled = [o("ai.clawfetch/mcp"), o("ai.smithery/arjunkmrm-fetch", repo=False), o("com.acme/fetch"),
                o("io.github.modelcontextprotocol/server-fetch")]
    assert [x["name"] for x in sorted(shuffled, key=lambda x: -rank(x, "fetch"))] == [
        "io.github.modelcontextprotocol/server-fetch", "com.acme/fetch", "ai.smithery/arjunkmrm-fetch", "ai.clawfetch/mcp"]


def test_a_suggested_app_name_is_short_and_valid():
    assert suggested_app("io.github.modelcontextprotocol/server-filesystem") == "filesystem"
    assert suggested_app("ai.clawfetch/mcp") == "clawfetch"
    assert suggested_app("com.example/notes-mcp") == "notes"
    assert suggested_app("x/2fa-tool") == "s_2fa_tool"
