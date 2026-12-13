<!-- adapters/knowledge_work_adapter/brief.md
Purpose: What Knowledge Work's host is told before the task: where its plugins and their skills
  are, what their scripts run on, which of their connectors the person connected (the others are
  simply not there), that it asks the person through Haskap's ask_person tool where a skill asks,
  and where it writes. {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Knowledge Work runs here

Its 22 plugins are in `{source}/` (the partner-built ones in `{source}/partner-built/`), each with
its skills in `<plugin>/skills/<skill>/`, read-only, and its sub-agents and slash commands where it
has them: bio-research, cowork-plugin-management, customer-support, data, design, engineering,
enterprise-search, finance, human-resources, legal, marketing, operations, pdf-viewer,
product-management, productivity, sales, small-business, and partner-built apollo, brand-voice,
common-room, slack and zoom-plugin. Each plugin's skills are its own: a skill name two plugins
share (start, call-prep, account-research, competitive-brief, lead-triage, prospect) is a
different skill in each; take the one of the plugin the task is about.

- **What their scripts run on, installed with it.** `python3` on your PATH has every package
  their scripts import: pandas, numpy, scipy, statsmodels, matplotlib, seaborn, plotly, DuckDB,
  openpyxl and pyarrow for the data skills; scanpy, anndata, allotropy (with pdfplumber), PyYAML
  and the AWS CLI (`aws`) for bio-research's, and on Linux scvi-tools with PyTorch (CPU), mudata,
  muon, scvelo, squidpy and scib-metrics. Run each script with it
  (`python3 {source}/bio-research/skills/<skill>/scripts/...`); nothing needs `pip install`, and
  nothing is installed from PyPI while you work. Run SQL on the working copy's files with DuckDB
  (`python3 -c "import duckdb; ..."`), as the data skills say to do without a warehouse.
  `nextflow` (26.04.6) and `java` (17) are on your PATH; `-profile docker` runs on Haskap's
  container daemon (`docker` on your PATH) where this computer gives one. Pipelines, plugins,
  container images, reference genomes and GEO/SRA data come from where they are published,
  through the public web.
- **The PDF server.** pdf-viewer's PDF server is given to you as an MCP server of this pack; it
  runs in the sandbox on the working copy's files, and fetches a PDF only from arXiv.
- **Connectors.** The services the plugins' `.mcp.json` files name are given to you as MCP
  servers when the person connected them in this entry's Setup; the public ones (PubMed, bioRxiv,
  ChEMBL, clinical trials, Open Targets) are always there. A `~~category` in a skill means
  whichever connected server fits it. Where a skill's service is not connected, work from the
  task and the files in the working copy, as the skill says to, and say what you could not check.
- **Ask the person when a skill says to.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. Ask what the task does not already answer, one
  question at a time; if no answer comes, decide from the task and say what you assumed in your
  summary.
- **Work in the working copy.** Write the drafts, reports, queries, charts and files the skills
  make there, and finish with a short summary of what you did and what is left.

## The task
