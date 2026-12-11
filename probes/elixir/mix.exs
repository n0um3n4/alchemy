defmodule Alchemy.StdioProbe.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_stdio_probe,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      deps: [{:anubis_mcp, "== 2.2.0"}]
    ]
  end
end
