"""Laptop plugin: the sandbox, and file tools with their undo steps (run on real temp folders)."""
import pytest

from atlas.domain.models import Risk
from atlas.infra.adapters.native import NativeRegistry, ToolError
from atlas.plugins.laptop import Sandbox, register_tools


@pytest.fixture
def laptop(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    (home / "Docs").mkdir(parents=True)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("secret")
    (home / "AppData").mkdir()
    (home / "notes.txt").write_text("buy milk")
    data.mkdir()
    reg = NativeRegistry()
    register_tools(reg, Sandbox(home, data))
    return home, data, reg.functions, reg.cards


@pytest.mark.parametrize("bad", ["../outside.txt", ".ssh/id_rsa", "AppData", "{data}/fernet.key", "Docs/../../x"])
async def test_sandbox_refuses_paths_outside_the_allowed_area(laptop, bad):
    home, data, fn, _ = laptop
    with pytest.raises(ToolError) as e:
        await fn["laptop__read_file"](bad.format(data=data))
    assert e.value.status == 403


async def test_listing_hides_hidden_and_system_folders(laptop):
    home, _, fn, _ = laptop
    names = [e["name"] for e in (await fn["laptop__list_files"]())["entries"]]
    assert names == ["Docs", "notes.txt"]
    assert (await fn["laptop__read_file"]("notes.txt"))["text"] == "buy milk"
    assert [m["name"] for m in (await fn["laptop__find_files"]("NOTES"))["matches"]] == ["notes.txt"]
    assert (await fn["laptop__find_files"]("id_rsa"))["matches"] == []


async def test_file_changes_never_overwrite_and_undo_cleanly(laptop):
    home, _, fn, _ = laptop
    out = await fn["laptop__write_file"]("Docs/todo.txt", "ship it")
    with pytest.raises(ToolError) as e:
        await fn["laptop__write_file"]("Docs/todo.txt", "again")
    assert e.value.status == 409

    moved = await fn["laptop__move"]("notes.txt", "Docs")
    assert (home / "Docs" / "notes.txt").exists()
    await fn["laptop__move"](src=moved["dst"], dst=moved["src"])                # move's own undo
    assert (home / "notes.txt").read_text() == "buy milk"

    trashed = await fn["laptop__move_to_trash"](out["path"])                    # write_file's undo
    assert not (home / "Docs" / "todo.txt").exists()
    await fn["laptop__restore_from_trash"](trashed["trash_id"])                 # move_to_trash's undo
    assert (home / "Docs" / "todo.txt").read_text() == "ship it"


async def test_undoing_create_folder_keeps_a_folder_that_already_existed(laptop):
    home, _, fn, _ = laptop
    out = await fn["laptop__create_folder"]("Docs")
    assert out["created"] is False
    await fn["laptop__remove_empty_folder"](out["path"], created=out["created"])
    assert (home / "Docs").is_dir()
    with pytest.raises(ToolError):
        await fn["laptop__move_to_trash"](".")                                  # never the root itself


async def test_risky_tools_are_marked_so_plans_must_ask_first(laptop):
    *_, cards = laptop
    assert cards["laptop__move_to_trash"].risk is Risk.DESTRUCTIVE
    assert cards["laptop__close_app"].risk is Risk.DESTRUCTIVE
    assert all(c.risk is Risk.READ for n, c in cards.items()
               if n.split("__")[1] in ("list_files", "read_file", "find_files", "system_info", "running_apps"))


async def test_open_and_close_refuse_unsafe_targets(laptop):
    *_, fn, _ = laptop
    for target in ("file:///C:/Windows/System32", "javascript:alert(1)", "../../secret.txt"):
        with pytest.raises(ToolError):
            await fn["laptop__open"](target)
    for name in ("explorer.exe", "python", "rm -rf /;"):
        with pytest.raises(ToolError):
            await fn["laptop__close_app"](name)
