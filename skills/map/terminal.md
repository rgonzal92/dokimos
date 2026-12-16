# Run the installed plugin from a terminal

This example uses POSIX shell syntax. Use it in sh, Bash or Zsh.
Choose a unique function name for each project.
Copy the example into your own terminal and replace the three placeholders
with the absolute paths for your active plugin, private plugin data and application.
Use shell quoting appropriate to each path. Keep local paths out of chat and source control.
The data folder must be outside the application.

```sh
orders_map() (
    launcher='/path/to/active/plugin/scripts/dokimos'
    data='/path/to/private/plugin/data'
    project='/path/to/orders'
    if [ ! -f "$launcher" ] || [ ! -x "$launcher" ]; then
        echo 'Check the active Dokimos launcher path.' >&2
        exit 1
    fi
    "$launcher" "$data" "$project" "$@"
)
```

1. In the application folder run `orders_map doctor`.
2. Ask the active plugin to run `doctor` in the same application folder.
3. Compare the version and build hash. If they differ, check all three paths
   before using the shortcut. Matching builds can still point to different projects.
4. Try `orders_map map unresolved --source 1 --files --reason "no local target"`
   to read the first source's saved warnings.
5. Add `--details` to see the saved module and name for each warning where available.

This shortcut always uses the chosen application folder. After a plugin
update, change a versioned launcher path by hand and repeat the comparison.
The function lasts for this shell session unless you save it yourself.
