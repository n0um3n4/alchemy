defmodule Alchemy.Ackcident.MixProject do
  use Mix.Project

  def project do
    [
      app: :alchemy_ackcident_lab,
      version: "0.0.1",
      elixir: "~> 1.18",
      package: [licenses: ["Unlicense"]],
      escript: [main_module: Alchemy.Ackcident.Cli, name: "ackcident_lab", emu_args: "-noinput"],
      deps: [{:amqp, "== 4.3.0"}, {:postgrex, "== 0.22.4"}]
    ]
  end

  def application, do: [extra_applications: [:logger]]
end
