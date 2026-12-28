import ts from "typescript";

export function ownsLabel(source: string, declaration: number, line: number) {
  const file = ts.createSourceFile("page.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const at = (node: ts.Node) => file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
  function visit(node: ts.Node): boolean {
    if (ts.isJsxText(node) && at(node) === line) {
      let parent: ts.Node = node.parent;
      while (parent && !ts.isFunctionLike(parent)) parent = parent.parent;
      if (!parent) return false;
      const start =
        ts.isArrowFunction(parent) && ts.isVariableDeclaration(parent.parent) ? parent.parent : parent;
      return at(start) === declaration;
    }
    return ts.forEachChild(node, (child) => visit(child) || undefined) ?? false;
  }
  return visit(file);
}
