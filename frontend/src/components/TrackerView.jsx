import { useAppState } from '../state/appState';
import { useTrackerHabit } from '../hooks/useTrackerHabit';
import HabitStateMaps from './cultivation/HabitStateMaps';
import HabitTimer from './cultivation/HabitTimer';
import TrackerHabitCard from './cultivation/TrackerHabitCard';
import { hasDayStates } from './cultivation/helpers';
import JournalSection from './tracker/JournalSection';
import TrackerCharts from './tracker/TrackerCharts';
import TrackerHeader from './tracker/TrackerHeader';
import TrackerLeaderboard from './tracker/TrackerLeaderboard';
import TrackerStats from './tracker/TrackerStats';

function TrackerView() {
  const {
    selectedTracker,
    canManageSelectedTracker,
    dailyProgress,
    currentMath,
    streakStats,
    consistency,
    weekdayBreakdown,
    moodTrend,
    effectiveStartDate,
    historicalChartData,
    buildHeatmap,
    shareStats,
    habitLogs,
    handleDeleteLog,
    updateLog,
    setIsSidebarOpen,
    setSelectedCategory,
    setIsLogModalOpen,
    setLogFormData,
    handleQuickBooleanLog,
    handleResetTracker,
    handleToggleTrackerStatus,
    handleArchiveTracker,
    handleUnarchiveTracker,
    openTrackerModal,
    handleDeleteTracker,
    journalFormData,
    setJournalFormData,
    handleJournalSubmit,
    journals,
    handleDeleteJournal,
    journalSearch,
    setJournalSearch
  } = useAppState();
  const trackerHabit = useTrackerHabit(selectedTracker?.id, habitLogs);

  if (!selectedTracker) return null;
  // A cultivated habit is judged by its stages and levels, so the tracker's streaks and history are left out.
  const ownHabit = trackerHabit?.tracker?.id === selectedTracker.id ? trackerHabit : null;
  const isHabit = Boolean(ownHabit) || hasDayStates(buildHeatmap);

  return (
    <div className="flex-1 overflow-y-auto">
      {/* Capped and split into columns: full-width cards stretched charts thin
          and left the heatmap in one corner on wide screens. */}
      <div className="mx-auto w-full max-w-screen-2xl" data-testid="tracker-content">
        <TrackerHeader
          selectedTracker={selectedTracker}
          canManageTracker={canManageSelectedTracker}
          dailyProgress={dailyProgress}
          effectiveStartDate={effectiveStartDate}
          setIsSidebarOpen={setIsSidebarOpen}
          setSelectedCategory={setSelectedCategory}
          setIsLogModalOpen={setIsLogModalOpen}
          setLogFormData={setLogFormData}
          onQuickBooleanLog={handleQuickBooleanLog}
          handleResetTracker={handleResetTracker}
          toggleTrackerStatus={handleToggleTrackerStatus}
          archiveTracker={handleArchiveTracker}
          unarchiveTracker={handleUnarchiveTracker}
          openTrackerModal={openTrackerModal}
          deleteTracker={handleDeleteTracker}
          isHabit={isHabit}
        />

        <TrackerHabitCard habit={trackerHabit} trackerDescription={selectedTracker.description} />
        {ownHabit?.kind === 'build' && !ownHabit.paused && !selectedTracker.archived_at && (
          <HabitTimer key={ownHabit.id} habitId={ownHabit.id} />
        )}
        {ownHabit && <HabitStateMaps key={`maps-${ownHabit.id}`} habit={ownHabit} />}

        <TrackerStats
          selectedTracker={selectedTracker}
          dailyProgress={dailyProgress}
          currentMath={currentMath}
          streakStats={streakStats}
          consistency={consistency}
          shareStats={shareStats}
          isHabit={isHabit}
        />

        <div className="flex flex-col px-4 pb-10 md:px-10">
          <TrackerCharts
            selectedTracker={selectedTracker}
            historicalChartData={historicalChartData}
            buildHeatmap={buildHeatmap}
            weekdayBreakdown={weekdayBreakdown}
            habitLogs={habitLogs}
            habitKind={trackerHabit?.kind}
            habitMarks={trackerHabit?.recent_marks}
            habitLevel={trackerHabit?.level}
            habitTolerance={trackerHabit?.tolerance}
            habitWeekdays={trackerHabit?.weekdays}
            isHabit={isHabit}
            deleteLog={handleDeleteLog}
            updateLog={updateLog}
          />

          <TrackerLeaderboard shareStats={shareStats} />

          <JournalSection
            journalFormData={journalFormData}
            setJournalFormData={setJournalFormData}
            handleJournalSubmit={handleJournalSubmit}
            journals={journals}
            deleteJournal={handleDeleteJournal}
            journalSearch={journalSearch}
            setJournalSearch={setJournalSearch}
            moodTrend={moodTrend}
          />
        </div>
      </div>
    </div>
  );
}

export default TrackerView;
