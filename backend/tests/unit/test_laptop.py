"""Laptop plugin: the sandbox, and file tools with their undo steps (run on real temp folders)."""
from pathlib import Path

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


@pytest.mark.parametrize("query", ["patent application draft", "patent drafts", "draft patent", "patent-application"])
async def test_find_matches_the_words_of_a_name(laptop, query):
    """'open my patent drafts' has to find patent_application_draft_US.docx: spaces, underscores, dashes, order and
    a plural don't matter."""
    home, _, fn, _ = laptop
    for name in ("Docs/patent_application_draft_US.docx", "Docs/patent-notes.txt", "Docs/drafting.md"):
        (home / name).write_text("x")
    names = [m["name"] for m in (await fn["laptop__find_files"](query))["matches"]]
    assert names[0] == "patent_application_draft_US.docx" and "drafting.md" not in names


async def test_open_says_how_to_find_a_file_it_doesnt_know(laptop):
    *_, cards = laptop
    assert "find the file by name first" in cards["laptop__open"].description


async def test_find_puts_the_file_you_named_first(laptop):
    """'open file 109': a plan opens the first match, so 109.pdf must beat 109-agreement.pdf wherever they sit."""
    home, _, fn, _ = laptop
    for name in ("Docs/109-agreement (1).pdf", "Docs/a109.jpg", "109-agreement.pdf", "Docs/109.pdf"):
        (home / name).write_text("x")
    names = [m["name"] for m in (await fn["laptop__find_files"]("109"))["matches"]]
    assert names[0] == "109.pdf" and set(names[1:3]) == {"109-agreement.pdf", "109-agreement (1).pdf"}
    assert names[-1] == "a109.jpg"
    assert [m["name"] for m in (await fn["laptop__find_files"]("109.pdf"))["matches"]] == ["109.pdf"]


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
        with pytest.raises(ToolError):
            await fn["laptop__open_link"](target)
    for name in ("explorer.exe", "python", "rm -rf /;"):
        with pytest.raises(ToolError):
            await fn["laptop__close_app"](name)


# ---------------------------------------------------------------- Desktop, Documents: told where they are, never swapped
async def test_a_moved_desktop_is_described_to_the_model_and_a_path_is_never_rewritten(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    real = home / "OneDrive" / "Desktop"
    real.mkdir(parents=True)
    data.mkdir()
    reg = NativeRegistry()
    box = Sandbox(home, data, known={"desktop": real})
    register_tools(reg, box)
    assert box.layout == {"Desktop": "OneDrive/Desktop"}
    from atlas.services.menu import render
    names = ("laptop__create_folder", "laptop__list_files", "laptop__find_files", "laptop__write_file",
             "laptop__move", "laptop__open")
    seen = "\n".join(render([reg.cards[n] for n in names]))
    assert seen.count("Desktop=OneDrive/Desktop") >= 6          # what the planner's menu shows, after its cut-off
    made = await reg.functions["laptop__create_folder"]("OneDrive/Desktop/aditya is a boy")
    assert (real / "aditya is a boy").is_dir() and made["path"] == str(real / "aditya is a boy")
    with pytest.raises(ToolError) as e:                       # as written, so it isn't there: and the error says where
        await reg.functions["laptop__create_folder"]("Desktop/second")
    assert e.value.status == 404 and "Desktop is at OneDrive/Desktop" in str(e.value)
    assert not (home / "Desktop").exists()


async def test_a_desktop_that_is_where_it_is_expected_needs_no_note(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    (home / "Desktop").mkdir(parents=True)
    data.mkdir()
    assert Sandbox(home, data, known={"desktop": home / "Desktop"}).layout == {}


async def test_a_moved_folder_outside_the_allowed_area_is_not_mentioned(tmp_path):
    home, data, elsewhere = tmp_path / "home", tmp_path / "data", tmp_path / "elsewhere"
    for d in (home, data, elsewhere):
        d.mkdir()
    assert Sandbox(home, data, known={"desktop": elsewhere}).layout == {}


async def test_the_sandbox_rules_apply_to_a_path_as_written(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    (home / "AppData").mkdir(parents=True)
    data.mkdir()
    with pytest.raises(ToolError) as e:
        Sandbox(home, data, known={}).path("AppData/x", must_exist=False)
    assert e.value.status == 403


async def test_a_folder_made_where_the_parent_doesnt_exist_says_which_one(laptop):
    home, _, fn, _ = laptop
    with pytest.raises(ToolError) as e:
        await fn["laptop__create_folder"]("Nowhere/new")
    assert e.value.status == 404 and "Nowhere doesn't exist" in str(e.value)
    assert not (home / "Nowhere").exists()


# ---------------------------------------------------------------- any computer
def test_linux_user_dirs_are_read_for_a_renamed_desktop(tmp_path):
    from atlas.plugins.laptop import xdg_folders
    text = (f'# comment\nXDG_DESKTOP_DIR="$HOME/Escritorio"\nXDG_DOWNLOAD_DIR="{tmp_path}/Descargas"\n'
            'XDG_MUSIC_DIR="relative/nonsense"\nXDG_PICTURES_DIR="/mnt/photos"\n')
    got = xdg_folders(text, tmp_path)
    assert got == {"desktop": tmp_path / "Escritorio", "downloads": tmp_path / "Descargas",
                   "pictures": Path("/mnt/photos")}


async def test_what_the_model_is_told_about_paths_has_no_user_name(laptop):
    home, _, _, cards = laptop
    text = " ".join(str(c.model_dump()) for c in cards.values())
    assert str(home) not in text and home.name not in text.replace("home", "")


async def test_create_folder_says_in_words_whether_it_made_the_folder_or_found_it(laptop):
    home, _, fn, _ = laptop
    first = await fn["laptop__create_folder"]("Receipts")
    again = await fn["laptop__create_folder"]("Receipts")
    assert first["created"] and "was created" in first["note"]
    assert not again["created"] and "already existed" in again["note"] and "nothing more to do" in again["note"]


# ---------------------------------------------------------------- what the model reads is whole and consistent
def test_no_desktop_tool_text_is_cut_off_or_asks_the_plan_for_approvals(tmp_path):
    from atlas.services.menu import ARG_DESC_MAX, DESC_MAX, render
    home, data = tmp_path / "home", tmp_path / "data"
    moved = {n: home / "OneDrive" / n.capitalize() for n in ("desktop", "documents", "pictures")}
    for d in (*moved.values(), data):
        d.mkdir(parents=True)
    reg = NativeRegistry()
    register_tools(reg, Sandbox(home, data, known=moved))
    for name, card in reg.cards.items():
        long = {k: len(v.get("description", "")) for k, v in card.input_schema["properties"].items()
                if len(" ".join(v.get("description", "").split())) > ARG_DESC_MAX}
        assert not long and len(" ".join(card.description.split())) <= DESC_MAX, (name, long, len(card.description))
        assert "approval step" not in render([card])[0], name
    assert "An app name" in render([reg.cards["laptop__open"]])[0]
