"""Read an ARIA role and name from an explicit selector without loading Playwright."""

import json

ROLES = frozenset(
    """
    alert alertdialog application article banner blockquote button caption cell checkbox code
    columnheader combobox complementary contentinfo definition deletion dialog directory document
    emphasis feed figure form generic grid gridcell group heading img insertion link list listbox
    listitem log main marquee math menu menubar menuitem menuitemcheckbox menuitemradio meter navigation
    none note option paragraph presentation progressbar radio radiogroup region row rowgroup rowheader
    scrollbar search searchbox separator slider spinbutton status strong subscript superscript switch
    tab table tablist tabpanel term textbox time timer toolbar tooltip tree treegrid treeitem
    """.split()
)

EXPLICIT_ROLE = """el => {
    const rawRole = el.getAttribute('role');
    if (!rawRole) return;
    if (rawRole.length > 2048) throw new Error();
    return rawRole.toLowerCase().split(' ').map(r => r.trim()).find(r => ROLES.includes(r));
}""".replace("ROLES", json.dumps(sorted(ROLES | {"mark"})))


def named_role(target: str) -> tuple[str, str] | None:
    prefix, _, value = target.partition(":")
    role, _, name = value.partition(":")
    return (role, name) if prefix == "role" and role in ROLES and name.strip() else None
