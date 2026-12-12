defmodule Alchemy.Synapse.Runtime do
  @moduledoc false
  use GenServer

  alias Alchemy.Synapse.{Ledger, Worker}

  @scan_ms 250

  def start_link(options), do: GenServer.start_link(__MODULE__, options)
  def wake(server), do: GenServer.cast(server, :wake)
  def interrupt(server, run_id), do: GenServer.cast(server, {:interrupt, run_id})
  def drain(server), do: GenServer.call(server, :drain, 8_000)

  @impl true
  def init(options) do
    schedule()
    {:ok, Map.merge(options, %{active: nil, closed: false}), {:continue, :scan}}
  end

  @impl true
  def handle_continue(:scan, state), do: {:noreply, dispatch(state)}

  @impl true
  def handle_cast(:wake, state), do: {:noreply, dispatch(state)}

  def handle_cast({:interrupt, id}, %{active: {id, task}} = state) do
    _ = Task.Supervisor.terminate_child(state.tasks, task.pid)
    {:noreply, state}
  end

  def handle_cast({:interrupt, _}, state), do: {:noreply, state}

  @impl true
  def handle_call(:drain, _from, state) do
    if state.active do
      {id, task} = state.active
      _ = Task.Supervisor.terminate_child(state.tasks, task.pid)
      _ = Ledger.failed(state.conn, id)
    end

    {:reply, :ok, %{state | closed: true}}
  end

  @impl true
  def handle_info(:scan, state) do
    schedule()
    {:noreply, dispatch(state)}
  end

  def handle_info({ref, result}, %{active: {id, %Task{ref: ref}}} = state) do
    Process.demonitor(ref, [:flush])
    {:noreply, finished(state, id, result)}
  end

  def handle_info({:DOWN, ref, :process, _, _}, %{active: {id, %Task{ref: ref}}} = state),
    do: {:noreply, finished(state, id, :interrupted)}

  defp schedule, do: Process.send_after(self(), :scan, @scan_ms)

  defp dispatch(%{active: nil, closed: false} = state) do
    with :ok <- Ledger.expire(state.conn, state.scope),
         {:ok, run} <- Ledger.claim(state.conn, state.scope, state.inputs) do
      task = Task.Supervisor.async_nolink(state.tasks, fn -> Worker.run(run, state) end)
      %{state | active: {run.id, task}}
    else
      _ -> state
    end
  end

  defp dispatch(state), do: state

  defp finished(state, id, result) do
    if result != :ok, do: Ledger.failed(state.conn, id)
    dispatch(%{state | active: nil})
  end
end
