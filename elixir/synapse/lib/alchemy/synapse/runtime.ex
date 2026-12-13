defmodule Alchemy.Synapse.Runtime do
  @moduledoc false
  use GenServer

  alias Alchemy.Synapse.{Ledger, Profile, Worker}

  @scan_ms 250
  @renew_ms 5_000

  def start_link(options), do: GenServer.start_link(__MODULE__, options)

  def start_workers(options, slots) when slots in 1..8 do
    options = Map.put_new_lazy(options, :owner, &Ledger.worker_id/0)

    children =
      for slot <- 1..slots do
        Supervisor.child_spec({__MODULE__, options}, id: slot)
      end

    Supervisor.start_link(children, strategy: :one_for_one)
  end

  def drain_workers(supervisor) do
    supervisor
    |> Supervisor.which_children()
    |> Enum.flat_map(fn
      {_id, pid, :worker, _modules} when is_pid(pid) -> [pid]
      _ -> []
    end)
    |> Task.async_stream(&drain/1, max_concurrency: 8, timeout: 9_000)
    |> Stream.run()
  end

  def wake(nil), do: :ok
  def wake(server), do: GenServer.cast(server, :wake)
  def interrupt(nil, _run_id), do: :ok
  def interrupt(server, run_id), do: GenServer.cast(server, {:interrupt, run_id})
  def drain(server), do: GenServer.call(server, :drain, 8_000)

  @impl true
  def init(options) do
    Process.send_after(self(), :scan, @scan_ms)
    Process.send_after(self(), :renew, @renew_ms)

    state =
      options
      |> Map.put_new_lazy(:owner, &Ledger.worker_id/0)
      |> Map.merge(%{active: nil, closed: false})

    {:ok, state, {:continue, :scan}}
  end

  @impl true
  def handle_continue(:scan, state), do: {:noreply, dispatch(state)}

  @impl true
  def handle_cast(:wake, state), do: {:noreply, dispatch(state)}

  def handle_cast({:interrupt, id}, %{active: {%{id: id}, task}} = state) do
    _ = Task.Supervisor.terminate_child(state.tasks, task.pid)
    {:noreply, state}
  end

  def handle_cast({:interrupt, _}, state), do: {:noreply, state}

  @impl true
  def handle_call(:drain, _from, state) do
    if state.active do
      {run, task} = state.active
      _ = Task.Supervisor.terminate_child(state.tasks, task.pid)
      _ = Ledger.release(state.conn, run)
    end

    {:reply, :ok, %{state | closed: true}}
  end

  @impl true
  def handle_info(:scan, state) do
    Process.send_after(self(), :scan, @scan_ms)
    {:noreply, dispatch(state)}
  end

  def handle_info(:renew, state) do
    Process.send_after(self(), :renew, @renew_ms)

    if state.active do
      {run, task} = state.active

      if Ledger.renew(state.conn, run) != :ok do
        _ = Task.Supervisor.terminate_child(state.tasks, task.pid)
      end
    end

    {:noreply, state}
  end

  def handle_info({ref, result}, %{active: {run, %Task{ref: ref}}} = state) do
    Process.demonitor(ref, [:flush])
    {:noreply, finished(state, run, result)}
  end

  def handle_info({:DOWN, ref, :process, _, _}, %{active: {run, %Task{ref: ref}}} = state),
    do: {:noreply, finished(state, run, :interrupted)}

  defp dispatch(%{active: nil, closed: false} = state) do
    inputs =
      case Map.fetch(state, :authorize) do
        {:ok, authorize} -> Enum.filter(state.inputs, &authorize.(state.scope, &1))
        :error -> state.inputs
      end

    with :ok <- Ledger.expire(state.conn, state.scope),
         {:ok, run} <-
           Ledger.claim(
             state.conn,
             state.scope,
             inputs,
             state.owner,
             Map.keys(Map.get(state, :profiles, Profile.versions()))
           ) do
      task = Task.Supervisor.async_nolink(state.tasks, fn -> Worker.run(run, state) end)
      %{state | active: {run, task}}
    else
      _ -> state
    end
  end

  defp dispatch(state), do: state

  defp finished(state, run, result) do
    case result do
      :ok -> :ok
      {:error, reason} -> Ledger.failed(state.conn, run, reason)
      _ -> Ledger.failed(state.conn, run)
    end

    dispatch(%{state | active: nil})
  end
end
