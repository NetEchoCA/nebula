#!/usr/bin/env bash
# Step: dashboard – adopted servers only. Their own Homepage gets nebula's background and
# icons that show up on the dark theme; everything else in it is left as it is. Asked in
# the --adopt wizard (ADOPT_HOMEPAGE_REFRESH). Backups of changed files: *.before-nebula-bg

step_dashboard() {
  is_yes "${ADOPTED:-no}" && is_yes "${ADOPT_HOMEPAGE_REFRESH:-no}" || return 0
  step "Dashboard (Homepage)"
  nebula_py homepage-refresh || warn "Couldn't refresh the Homepage dashboard – see above"
}
