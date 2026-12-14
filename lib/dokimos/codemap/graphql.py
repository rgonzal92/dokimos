"""Read operations and input types, loading the schema parser only on source changes."""

from dokimos.core.models import Symbol


def extract(source: str, offset: int = 0) -> list[Symbol]:
    from graphql import (
        EnumTypeDefinitionNode,
        FieldNode,
        GraphQLError,
        InputObjectTypeDefinitionNode,
        NonNullTypeNode,
        OperationDefinitionNode,
        parse,
        print_ast,
    )

    symbols = []
    try:
        document = parse(source)
    except GraphQLError:
        return [Symbol("unresolved", "GraphQL", offset + 1)]
    for definition in document.definitions:
        line = offset + (definition.loc.start_token.line if definition.loc else 1)
        if isinstance(definition, OperationDefinitionNode):
            name = definition.name.value if definition.name else f"anonymous_{line}"
            item = Symbol("operation", name, line, aliases=[name + "Document"])
            for field in definition.selection_set.selections:
                if isinstance(field, FieldNode):
                    item.refs.append(("resolver", field.name.value))
            for variable in definition.variable_definitions or ():
                item.refs.append(("input", print_ast(variable.type).strip("[]!")))
        elif isinstance(definition, InputObjectTypeDefinitionNode):
            item = Symbol("input", definition.name.value, line)
            for prop in definition.fields or ():
                rule = "required" if isinstance(prop.type, NonNullTypeNode) else "optional"
                target = print_ast(prop.type).strip("[]!")
                item.rules.append((prop.name.value, rule, target))
                item.refs.extend([("enum", target), ("input", target)])
            item.refs.append(("validator", item.name))
        elif isinstance(definition, EnumTypeDefinitionNode):
            item = Symbol("enum", definition.name.value, line)
            item.rules.append((item.name, "enum", "|".join(v.name.value for v in definition.values or ())))
        else:
            continue
        symbols.append(item)
    return symbols
