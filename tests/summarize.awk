BEGIN { FS = "[ =]" }
/^offline (default|shared) (MISSING|BUSY|UNCHECKED|LOCK_PRESENT) seconds=/ {
  printf "- Saved Profile (%s) %s — %.1f ms\n", $2, $3, 1000*$5
}
/^(guard|cli) seconds=/ {
  count[$1]++
  total[$1] += $3
  if ($3 > peak[$1]) peak[$1] = $3
}
END {
  for (name in count)
    printf "- %s — %d calls, %.1f ms average, %.1f ms maximum\n", name, count[name], 1000*total[name]/count[name], 1000*peak[name]
}
