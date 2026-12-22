"""Read operations and input types, loading the schema parser only on source changes."""

from dokimos.core.models import Symbol


def _spreads(root: object) -> list[str]:
    from graphql import FragmentSpreadNode

    names: list[str] = []

    def walk(selection_set: object) -> None:
        for sel in getattr(selection_set, "selections", ()):
            if isinstance(sel, FragmentSpreadNode):
                names.append(sel.name.value)
            elif nested := getattr(sel, "selection_set", None):
                walk(nested)

    walk(getattr(root, "selection_set", None))
    return names


def _definition(definition: object, offset: int, named_only: bool) -> Symbol | None:
    import graphql as gql

    loc = getattr(definition, "loc", None)
    line = offset + (loc.start_token.line if loc else 1)
    if isinstance(definition, gql.OperationDefinitionNode) and (definition.name or not named_only):
        name = definition.name.value if definition.name else f"anonymous_{line}"
        item = Symbol(
            "operation", name, line, aliases=[name + "Document"], category=definition.operation.value
        )
        item.refs.extend(
            ("resolver", f.name.value)
            for f in definition.selection_set.selections
            if isinstance(f, gql.FieldNode)
        )
        item.refs.extend(
            ("input", gql.print_ast(v.type).strip("[]!")) for v in definition.variable_definitions or ()
        )
        item.spreads = _spreads(definition)
        return item
    if isinstance(definition, gql.FragmentDefinitionNode):
        return Symbol("fragment", definition.name.value, line, spreads=_spreads(definition))
    if isinstance(definition, gql.InputObjectTypeDefinitionNode):
        item = Symbol("input", definition.name.value, line)
        for prop in definition.fields or ():
            rule = "required" if isinstance(prop.type, gql.NonNullTypeNode) else "optional"
            target = gql.print_ast(prop.type).strip("[]!")
            item.rules.append((prop.name.value, rule, target))
            item.refs.extend([("enum", target), ("input", target)])
        item.refs.append(("validator", item.name))
        return item
    if isinstance(definition, gql.EnumTypeDefinitionNode):
        values = "|".join(v.name.value for v in definition.values or ())
        return Symbol("enum", definition.name.value, line, rules=[(definition.name.value, "enum", values)])
    return None


def extract(source: str, offset: int = 0, *, named_only: bool = False) -> list[Symbol]:
    from graphql import GraphQLError, parse

    try:
        document = parse(source)
    except GraphQLError:
        return [Symbol("unresolved", "GraphQL", offset + 1, reason="GraphQL parse failure")]
    return [
        item for defn in document.definitions if (item := _definition(defn, offset, named_only)) is not None
    ]
