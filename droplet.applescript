on open droppedItems
	repeat with itemRef in droppedItems
		set itemPath to POSIX path of itemRef
		do shell script "/path/to/fcp-auto-subtitle/run.sh " & quoted form of itemPath & " --open-fcp"
	end repeat
end open

on run
	set chosenFile to choose file with prompt "選擇要自動上字幕的影片或音訊檔："
	set itemPath to POSIX path of chosenFile
	do shell script "/path/to/fcp-auto-subtitle/run.sh " & quoted form of itemPath & " --open-fcp"
end run
