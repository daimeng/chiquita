import tournaments from './tournaments.json'
import players from './players.json'
import { parquetMetadata, parquetRead } from 'hyparquet'
import { deleteDB, openDB, unwrap } from 'idb'

export const DBNAME = 'wtt'
export const playerById = new Map()
for (let i = 0; i < players.length; i++) {
  playerById.set(players[i].id, players[i])
}
export const tournamentById = new Map()
for (let i = 0; i < tournaments.length; i++) {
  tournaments[i].ShortName = tournaments[i].EventName
    .replace('WTT', '')
    .replace('ITTF', '')
    .replace('World Table Tennis Championships', 'WTTC')
    .replace('Star Contender', 'Star C')
    .replace('Contender', 'Cont')
    .replace('Champions', 'Champ')
    .replace('Feeder', 'Fdr')
    .replace(/(.+) presented(.+)/i, '$1')
  tournaments[i].StartDate = tournaments[i].StartDateTime.slice(0, 10)
  tournaments[i].EndDate = tournaments[i].EndDateTime.slice(0, 10)
  tournaments[i].Start = Date.parse(tournaments[i].StartDateTime)
  tournaments[i].End = Date.parse(tournaments[i].EndDateTime)
  tournaments[i].Index = i
  tournamentById.set(tournaments[i].EventId, tournaments[i])
}
export const tournamentsByIx = tournaments

const FETCH_BATCH_SIZE = 12

function writeBatchRows(rawdb, batchItems) {
  if (!batchItems.length) return Promise.resolve()
  return new Promise((resolve, reject) => {
    const tx = rawdb.transaction(['matches', 'doubles'], 'readwrite')
    tx.oncomplete = () => resolve()
    tx.onerror = () => reject(tx.error)
    tx.onabort = () => reject(tx.error || new Error('IndexedDB batch transaction aborted'))

    const matchesStore = tx.objectStore('matches')
    const doublesStore = tx.objectStore('doubles')

    for (let k = 0; k < batchItems.length; k++) {
      const { event_id, rows: data } = batchItems[k]
      for (let row = 0; row < data.length; row++) {
        const fmt = data[row][0]
        if (fmt === 'D') {
          doublesStore.put({
            event_id,
            fmt,
            gender: data[row][1],
            stage: data[row][2],
            stage_id: data[row][3],
            duration: data[row][4],
            a_id: data[row][5],
            b_id: data[row][6],
            x_id: data[row][7],
            y_id: data[row][8],
            res_a: data[row][9],
            res_x: data[row][10],
            scores: data[row][11],
            team: data[row][12],
          })
        } else {
          matchesStore.put({
            event_id,
            fmt,
            gender: data[row][1],
            stage: data[row][2],
            stage_id: data[row][3],
            duration: data[row][4],
            a_id: data[row][5],
            x_id: data[row][7],
            res_a: data[row][9],
            res_x: data[row][10],
            scores: data[row][11],
            team: data[row][12],
          })
        }
      }
    }
  })
}

export const initDB = async () => {
  const db = await openDB(DBNAME, 4, {
    upgrade(db, oldVersion, newVersion, transaction, event) {
      console.log('Setting up db schema...')
      console.log(oldVersion, newVersion, transaction, event)
      if (db.objectStoreNames.contains('matches')) {
        db.deleteObjectStore('matches')
      }
      if (db.objectStoreNames.contains('doubles')) {
        db.deleteObjectStore('doubles')
      }
      const matches = db.createObjectStore('matches', { keyPath: 'id', autoIncrement: true })
      matches.createIndex('event_id', 'event_id', { unique: false })
      matches.createIndex('a_id', 'a_id', { unique: false })
      matches.createIndex('x_id', 'x_id', { unique: false })

      const doubles = db.createObjectStore('doubles', { keyPath: 'id', autoIncrement: true })
      doubles.createIndex('event_id', 'event_id', { unique: false })
      doubles.createIndex('a_id', 'a_id', { unique: false })
      doubles.createIndex('b_id', 'b_id', { unique: false })
      doubles.createIndex('x_id', 'x_id', { unique: false })
      doubles.createIndex('y_id', 'y_id', { unique: false })
    },
    blocking(_currentVersion, _blockedVersion, event) {
      // Allow another tab's upgrade or deleteDB() to proceed instead of deadlocking
      event.target.close()
    },
  })
  window.db = db

  const missing = []
  for (let i = 0; i < tournaments.length; i++) {
    const event_id = tournaments[i].EventId
    const [hasMatch, hasDoubles] = await Promise.all([
      db.getFromIndex('matches', 'event_id', event_id),
      db.getFromIndex('doubles', 'event_id', event_id),
    ])
    if (hasMatch == null && hasDoubles == null) {
      missing.push(event_id)
    }
  }

  const rawdb = unwrap(db)
  for (let start = 0; start < missing.length; start += FETCH_BATCH_SIZE) {
    const batch = missing.slice(start, start + FETCH_BATCH_SIZE)
    const settled = await Promise.allSettled(
      batch.map(async (event_id) => {
        const resp = await fetch(`./matches/${event_id}.parquet`)
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status} for event ${event_id}`)
        }
        const arrayBuffer = await resp.arrayBuffer()
        parquetMetadata(arrayBuffer)
        let rows = []
        await parquetRead({
          file: arrayBuffer,
          onComplete: (data) => {
            rows = data
          },
        })
        return { event_id, rows }
      })
    )

    const toWrite = []
    for (let j = 0; j < settled.length; j++) {
      const outcome = settled[j]
      const event_id = batch[j]
      if (outcome.status !== 'fulfilled') {
        console.warn(`Failed to load event ${event_id}:`, outcome.reason)
        continue
      }
      toWrite.push(outcome.value)
    }

    try {
      await writeBatchRows(rawdb, toWrite)
    } catch (err) {
      console.warn('Failed to store batch in IndexedDB:', err)
    }
  }

  return db
}

export async function resetDB() {
  try {
    if (window.db) {
      window.db.close()
      window.db = null
    }
    await Promise.race([
      deleteDB(DBNAME),
      new Promise((r) => setTimeout(r, 2000)),
    ])
  } catch (err) {
    console.warn('Error resetting IndexedDB:', err)
  }
  window.location.reload()
}
